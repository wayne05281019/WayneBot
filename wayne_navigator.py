# -*- coding: utf-8 -*-
"""
WayneBot 核心模組：買低賣高決策卡與 180 日 K 線趨勢圖引擎
檔案名稱：wayne_navigator.py
"""

import itertools
import copy
import os
import re
import sqlite3
import time
import urllib.request
from datetime import datetime
from typing import Optional
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
import matplotlib.patches as patches
import matplotlib.font_manager as fm
import matplotlib.colors as mcolors
from matplotlib.lines import Line2D
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import lru_cache, wraps
from threading import Lock, RLock, local
import logging
import pandas as pd
import numpy as np

logger = logging.getLogger("WayneBot.Navigator")

# pyplot 全域狀態非 thread-safe；四圖並行會畫出空白／殘缺檔（標題在、K 線不見）。
# FreeType／Agg 畫字非執行緒安全。量字（_glyph_w_pt）與 savefig／draw 必須同一把鎖，
# 不准再分 _FT_LOCK／mpl_render 兩把——兩鎖並行會 malloc Abort（上詮／大立光查股）。
# RLock：chips／導航已在外層 mpl_render 時，_savefig_lookup_png／量字仍可巢狀再進。
_MPL_RENDER_LOCK = RLock()
# 全進程單一 paint worker：查股／壓撐三張／勝率／大盤／飆大結構若用 to_thread
# 並行開多條，wait_for 會把「等鎖時間」算進逾時，且逾時後執行緒仍占鎖拖垮下一檔。
# 量字／savefig 仍走 mpl_render；此 executor 是入口排隊，不准互踩。
_MPL_PAINT_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="wayne-mpl")
_MPL_PAINT_TLS = local()


@contextmanager
def mpl_render():
    _MPL_RENDER_LOCK.acquire()
    try:
        yield
    finally:
        _MPL_RENDER_LOCK.release()


def _mpl_paint_worker_active() -> bool:
    return bool(getattr(_MPL_PAINT_TLS, "active", False))


def submit_mpl_paint(fn, /, *args, **kwargs):
    """把產圖丟進單一 worker，回 concurrent.futures.Future。

    已在 paint worker 內呼叫時改同步跑（避免巢狀 run_mpl_paint 死鎖）。
    """
    if _mpl_paint_worker_active():
        from concurrent.futures import Future

        fut: Future = Future()
        try:
            fut.set_result(fn(*args, **kwargs))
        except BaseException as exc:
            fut.set_exception(exc)
        return fut

    def _wrapped():
        _MPL_PAINT_TLS.active = True
        try:
            return fn(*args, **kwargs)
        finally:
            _MPL_PAINT_TLS.active = False

    return _MPL_PAINT_EXECUTOR.submit(_wrapped)


def run_mpl_paint(fn, /, *args, **kwargs):
    """同步：在單一 paint worker 跑完才回（腳本／批次用）。"""
    return submit_mpl_paint(fn, *args, **kwargs).result()


def _mpl_serial(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        with mpl_render():
            return fn(*args, **kwargs)

    return wrapped
_FT_FONTS = {}
_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_BUNDLE_FONTS = os.path.join(_MODULE_DIR, "fonts")

try:
    from config import get_charts_dir, get_db_path
except Exception:
    def get_db_path():
        return os.getenv("WAYNE_DB_PATH") or os.getenv("DB_PATH") or "data/wayne_market.db"

    def get_charts_dir():
        return os.getenv("WAYNE_CHARTS_DIR") or os.path.join("data", "charts")

BASE_DIR = os.path.dirname(get_db_path()) or "."
DB_PATH = get_db_path()
OUTPUT_DIR = get_charts_dir()
os.makedirs(OUTPUT_DIR, exist_ok=True)

_CHART_PATH_SEQ = itertools.count()


def unique_chart_path(charts_dir: str, stock_id: str, kind: str, uid: str = "") -> str:
    """每人每次出圖獨立檔名，避免兩人同時查同一檔互相覆蓋。"""
    safe = str(stock_id or "").strip()[:6] or "x"
    who = str(uid or "0").strip()[:16]
    tag = f"{who}_{os.getpid()}_{int(time.time() * 1000)}_{next(_CHART_PATH_SEQ)}"
    return os.path.join(charts_dir or ".", f"{safe}_{kind}_{tag}.png")


# Telegram 會把圖拉到對話框寬；來源 DPI 太低就糊。字級相對圖寬不變，只加像素。
# 排版（figsize／字級）鎖定。結構圖／大量撐壓／導航＝橫式原版，尺寸已滿意不准改。
# 高低卡＝勝率買點同一套：內容高度 H×0.076、原生直式像素送出（能大就大）。
# 介紹卡外框對齊這格（上市／上櫃／興櫃同一套），內文回流填滿同一畫布。
# 不准再 letterbox 成 4:5——點開會變小。
CARD_PNG_DPI = 220
GLANCE_PNG_DPI = 220
CARD_FIG_W = 7.1
GLANCE_FIG_W = CARD_FIG_W
NAV_CHART_DPI = 320
# 查股 JPEG：對齊壓力區提質路線；q90＋無色度抽樣，縮圖清晰、點開仍 <TG 上限。
LOOKUP_JPEG_QUALITY = 95
# 上下疊字行距（資料座標）。13pt 字高約 2.54，舊 2.25 會黏成一行。
_OHLC_STACK = 2.95
_NAV_STACK = 2.80
_STANCE_NOTE_STACK = 2.58
_LR_PRIM_DY = 1.78
_LR_SEC_DY = 1.92

# 同人連查／同檔翻回：指紋不變就複製，不進 paint。盤中現價進指紋，變了必 miss。
# 180s：盤後／同價連按更快；指紋含現價／時戳，盤中變價仍必重渲（不准假即時）。
_LOOKUP_RENDER_TTL_SEC = 180.0
_LOOKUP_RENDER_LOCK = Lock()
_LOOKUP_RENDER_MEMO: dict = {}
_LOOKUP_RENDER_MEMO_MAX = 128


def clear_lookup_render_cache() -> None:
    with _LOOKUP_RENDER_LOCK:
        _LOOKUP_RENDER_MEMO.clear()


def _lookup_card_fingerprint(card: Optional[dict]) -> tuple:
    if not isinstance(card, dict):
        return ()
    close = 0.0
    try:
        close = float(card.get("close") or card.get("last_close") or 0)
    except (TypeError, ValueError):
        close = 0.0
    profit = card.get("profit_pct")
    try:
        profit_r = round(float(profit), 3) if profit is not None else None
    except (TypeError, ValueError):
        profit_r = None
    # 表首列升降／升降註會畫藥丸；漏掉會讓雙標／單標 memo 互撞（CI png_layout 紅）。
    trend = trend_note = ""
    nrows = 0
    try:
        tbl = card.get("table")
        if tbl is not None and len(tbl):
            nrows = int(len(tbl))
            row0 = tbl.iloc[0]
            trend = str(row0.get("升降") or "")
            trend_note = str(row0.get("升降註") or "")
    except Exception:
        trend = trend_note = ""
        nrows = 0
    vol_r = None
    try:
        if card.get("volume") is not None:
            vol_r = round(float(card.get("volume") or 0), 0)
    except (TypeError, ValueError):
        vol_r = None
    ohlc_r = None
    try:
        if card.get("is_live"):
            ohlc_r = (
                round(float(card.get("open") or 0), 4),
                round(float(card.get("high") or 0), 4),
                round(float(card.get("low") or 0), 4),
            )
    except (TypeError, ValueError):
        ohlc_r = None
    try:
        from sync_struct_vol_notes import notes_fingerprint as _sv_notes_fp

        sv_fp = _sv_notes_fp(card)
    except Exception:
        sv_fp = ("sync-struct-vol-v1", 0, ())
    return (
        str(card.get("stock_id") or ""),
        str(card.get("latest_date") or card.get("as_of") or ""),
        round(close, 4),
        vol_r,
        ohlc_r,
        profit_r,
        str(card.get("stance") or ""),
        str(card.get("query_date") or ""),
        str(card.get("query_clock") or ""),
        str(card.get("heat") or card.get("temp_label") or ""),
        str(card.get("buy_verdict") or ""),
        str(card.get("sell_action") or ""),
        trend,
        trend_note,
        nrows,
        int(bool(card.get("is_live"))),
        int(bool((card.get("vol_chip_exchange") or {}).get("hit"))),
        # SYNC-STRUCT-VOL 圖註開關／他位（大量撐壓 memo）
        sv_fp,
    )


def _lookup_tape_fingerprint(tape: Optional[dict]) -> tuple:
    if not isinstance(tape, dict):
        return ()
    return (
        str(tape.get("as_of") or tape.get("date") or ""),
        str(tape.get("volume") or tape.get("vol") or ""),
        str(tape.get("foreign") or ""),
        str(tape.get("trust") or ""),
        str(tape.get("headline") or tape.get("vol_rank") or ""),
    )


def _lookup_render_memo_get(key: tuple, save_path: str) -> str:
    import shutil

    now = time.monotonic()
    with _LOOKUP_RENDER_LOCK:
        hit = _LOOKUP_RENDER_MEMO.get(key)
        if not hit:
            return ""
        ts, src = hit
        if now - float(ts) > _LOOKUP_RENDER_TTL_SEC or not src or not os.path.isfile(src):
            _LOOKUP_RENDER_MEMO.pop(key, None)
            return ""
    out = str(save_path or src)
    try:
        if os.path.abspath(src) != os.path.abspath(out):
            os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
            shutil.copy2(src, out)
        return out
    except Exception:
        return ""


def _lookup_render_memo_put(key: tuple, path: str) -> None:
    if not path or not os.path.isfile(path):
        return
    # 穩定副本：scratch 檔名每次不同且可能被清；暖路徑要靠這份活過 TTL。
    try:
        memo_dir = os.path.join(OUTPUT_DIR, "_lookup_memo")
        os.makedirs(memo_dir, exist_ok=True)
        digest = abs(hash(key)) % (10**12)
        kind = str(key[0]) if key else "x"
        stable = os.path.join(memo_dir, f"{kind}_{digest}.jpg")
        if os.path.abspath(path) != os.path.abspath(stable):
            import shutil

            shutil.copy2(path, stable)
            path = stable
    except Exception:
        pass
    with _LOOKUP_RENDER_LOCK:
        if len(_LOOKUP_RENDER_MEMO) >= _LOOKUP_RENDER_MEMO_MAX:
            oldest = sorted(_LOOKUP_RENDER_MEMO.items(), key=lambda kv: kv[1][0])[
                : _LOOKUP_RENDER_MEMO_MAX // 2
            ]
            for k, _ in oldest:
                _LOOKUP_RENDER_MEMO.pop(k, None)
        _LOOKUP_RENDER_MEMO[key] = (time.monotonic(), str(path))


def _savefig_lookup_png(fig, save_path: str, dpi: int) -> str:
    """查股直出 JPEG（路徑可仍叫 .png）。少一趟 PNG 壓縮，相簿再裁 4:5。

    存檔＝Agg draw＝FreeType 量字；必須進 mpl_render，否則介紹∥高低卡
    或勝率壓區∥卡會互踩（上詮／大立光等同業列多、圖較高較易中）。
    """
    with mpl_render():
        fig.savefig(
            save_path,
            format="jpeg",
            dpi=dpi,
            facecolor=fig.get_facecolor(),
            # 無色度抽樣：細線／灰短柱／小字在縮圖比較保得住
            pil_kwargs={
                "quality": int(LOOKUP_JPEG_QUALITY),
                "optimize": False,
                "subsampling": 0,
            },
        )
    return save_path


def _new_lookup_figure(figsize, dpi: int, facecolor: str):
    """獨立 Figure＋Agg canvas：介紹／高低卡可真並行，不吃 pyplot 全域鎖。"""
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    fig = Figure(figsize=figsize, dpi=dpi, facecolor=facecolor)
    FigureCanvasAgg(fig)
    return fig


def _close_lookup_figure(fig) -> None:
    try:
        fig.clear()
    except Exception:
        pass
    try:
        import matplotlib.pyplot as plt

        plt.close(fig)
    except Exception:
        pass

# 靜態字重打進 fonts/，Render 開機不必再壓可變字型（那一步會讓第一檔查詢空等一兩分鐘）。
_WEIGHT_TEXT, _WEIGHT_BOLD = 560, 860
_WEIGHT_FILES = {}


def _finite_num(val):
    """有限數字才回傳；NaN／None／非數字不當 0、也不印 +nan%。"""
    if val is None:
        return None
    try:
        v = float(val)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(v):
        return None
    return v


def _pos_px(val) -> float:
    v = _finite_num(val)
    return v if v is not None and v > 0 else 0.0


def bundled_weight_path(step: int) -> str:
    return os.path.join(_BUNDLE_FONTS, f"NotoSansTC-w{int(step)}.ttf")


def _pick_font_path() -> str:
    for cand in (
        bundled_weight_path(_WEIGHT_TEXT),
        os.path.join(BASE_DIR, "NotoSansTC-Regular.otf"),
        os.path.join(_MODULE_DIR, "NotoSansTC-Regular.otf"),
    ):
        if cand and os.path.exists(cand):
            return cand
    return os.path.join(BASE_DIR, "NotoSansTC-Regular.otf")


FONT_PATH = _pick_font_path()
if not os.path.exists(FONT_PATH):
    try:
        FONT_URL = "https://github.com/google/fonts/raw/main/ofl/notosanstc/NotoSansTC%5Bwght%5D.ttf"
        with urllib.request.urlopen(FONT_URL, timeout=15) as resp:
            with open(FONT_PATH, "wb") as out:
                out.write(resp.read())
        fm.fontManager.addfont(FONT_PATH)
    except Exception:
        pass
else:
    try:
        fm.fontManager.addfont(FONT_PATH)
    except Exception:
        pass
# 靜態字重檔只有 560／860，rc 預設 weight=normal 會 findfont 警告。
# 中文一律走 _fp(fname=…)，預設軸字用 DejaVu。
plt.rcParams['font.sans-serif'] = ['DejaVu Sans', 'Arial']

plt.rcParams['axes.unicode_minus'] = False


def _weight_step(weight) -> int:
    return _WEIGHT_BOLD if int(weight) >= 750 else _WEIGHT_TEXT


def _weight_font_path(weight: int) -> str:
    step = _weight_step(weight)
    cached = _WEIGHT_FILES.get(step)
    if cached is not None:
        return cached
    bundled = bundled_weight_path(step)
    if os.path.exists(bundled):
        out = bundled
    else:
        out = os.path.join(BASE_DIR, f"NotoSansTC-w{step}.ttf")
        if not os.path.exists(out):
            try:
                from fontTools.ttLib import TTFont
                from fontTools.varLib import instancer

                src = TTFont(FONT_PATH)
                if "fvar" not in src:
                    _WEIGHT_FILES[step] = FONT_PATH
                    return FONT_PATH
                inst = instancer.instantiateVariableFont(src, {"wght": step}, inplace=False)
                inst["OS/2"].usWeightClass = step
                tmp = f"{out}.{os.getpid()}.tmp"
                inst.save(tmp)
                os.replace(tmp, out)
            except Exception:
                _WEIGHT_FILES[step] = FONT_PATH if os.path.exists(FONT_PATH) else ""
                return _WEIGHT_FILES[step]
    try:
        fm.fontManager.addfont(out)
    except Exception:
        pass
    _WEIGHT_FILES[step] = out
    return out


def _ft_font(weight: int):
    path = _weight_font_path(weight)
    font = _FT_FONTS.get(path)
    if font is None:
        font = fm.get_font(path)
        _FT_FONTS[path] = font
    return font


_FONTS_WARMED = False


def prewarm_card_fonts() -> None:
    """開機載入打包好的兩個靜態字重，避免第一檔查詢才去壓字型。

    一併預建常用字級 FontProperties（介紹／高低卡／結構／大量區），
    冷啟第一檔少一次 findfont／開檔。
    """
    global _FONTS_WARMED
    if _FONTS_WARMED:
        return
    _weight_font_path(_WEIGHT_TEXT)
    _weight_font_path(_WEIGHT_BOLD)
    with mpl_render():
        _ft_font(_WEIGHT_TEXT)
        _ft_font(_WEIGHT_BOLD)
        # 常用字級：查股四張＋大盤附圖都吃這組，不准省略 bold
        for sz in (8.0, 9.0, 10.0, 11.0, 12.0, 13.0, 15.0, 18.0, 28.0, 32.0):
            _fp(sz, "normal")
            _fp(sz, "bold")
    _FONTS_WARMED = True


def try_decision_card_memo(card: dict, save_path: str) -> str:
    """暖路徑：同指紋高低卡短 TTL 命中就複製，不進 paint／Agg。

    盤中現價／時戳進指紋；變了就 miss，不准拿過期收冒充盤中。
    miss 回 "" → 呼叫端再 submit_mpl_paint(render_decision_card_png)。
    """
    if not card or card.get("error") or not save_path:
        return ""
    memo_key = (
        "card",
        _lookup_card_fingerprint(card),
        int(CARD_PNG_DPI),
        int(LOOKUP_JPEG_QUALITY),
    )
    return _lookup_render_memo_get(memo_key, save_path) or ""


def try_glance_memo(
    stock_id: str,
    card: dict,
    tape: Optional[dict],
    save_path: str,
    db_path: str = "",
    *,
    fundamentals_ready: bool = False,
) -> str:
    """暖路徑：同指紋介紹圖短 TTL 命中就複製，不進 paint／Agg。

    指紋含卡＋tape＋營收；現價變或營收補進會 miss。miss 回 ""。
    fundamentals_ready=True：呼叫端已在 paint 外 ensure 過，這裡不再同步重抓。
    """
    if not card or card.get("error") or not save_path or not stock_id:
        return ""
    dbp = db_path or get_db_path()
    if not fundamentals_ready:
        try:
            # 與 render_first_glance_png 同序：先 ensure 再指紋，不准鎖死舊營收圖
            from fundamentals import ensure_stock_fundamentals

            ensure_stock_fundamentals(dbp, stock_id)
        except Exception:
            pass
    try:
        from fundamentals import stock_fundamentals_fingerprint

        fund_fp = stock_fundamentals_fingerprint(dbp, stock_id)
    except Exception:
        fund_fp = ()
    # 須與 render_first_glance_png 指紋同版；暖路徑預設 slim（dense=False）
    memo_key = (
        "glance",
        str(stock_id or ""),
        _lookup_card_fingerprint(card),
        _lookup_tape_fingerprint(tape if isinstance(tape, dict) else {}),
        fund_fp,
        int(GLANCE_PNG_DPI),
        int(LOOKUP_JPEG_QUALITY),
        "match-card-076-fund-rev2line-v81-glance-slim",
        "slim",
    )
    return _lookup_render_memo_get(memo_key, save_path) or ""


def normalize_ohlc(df: pd.DataFrame, db_path: str = None) -> tuple:
    """除權／錯價還原。回傳 (df, notes)。

    優先用官方除權息表（ex_rights：參考價／前收盤）。沒公告的減資／分割仍用跳空啟發式。
    單日 10 倍跳動多半是匯入錯價。無量且開高低收同一價的假 K 不參與滾動高低。
    """
    if df is None or df.empty:
        return df, []
    out = df.copy()
    for col in ("open", "high", "low", "close"):
        if col in out.columns:
            out[col] = pd.to_numeric(out[col], errors="coerce")
    if "volume" in out.columns:
        out["volume"] = pd.to_numeric(out["volume"], errors="coerce").fillna(0.0)
    else:
        out["volume"] = 0.0
    notes = []
    n = len(out)
    if n < 3:
        out["is_halt"] = False
        return out, notes

    official = set()
    sid = ""
    if "stock_id" in out.columns and len(out):
        sid = str(out["stock_id"].iloc[-1] or "")
    dates = out["date"].astype(str).str.replace("-", "", regex=False)
    # as_of／截斷序列：不准套用「尖端日之後」才寫進庫的除權／啟發式，
    # 否則釘歷史日的 CaryBot 驗收會被未來跳空乘歪（3105 9/1 492→376）。
    tip_day = ""
    if len(dates):
        try:
            tip_day = str(dates.iloc[-1] or "").replace("-", "")[:8]
        except Exception:
            tip_day = str(dates.to_numpy()[-1] or "").replace("-", "")[:8]
    if sid:
        try:
            from ex_rights import OFFICIAL_EX_SRC, load_ex_rights

            for ev in load_ex_rights(sid, db_path):
                ex = str(ev.get("ex_date") or "")
                factor = float(ev.get("factor") or 0)
                if len(ex) != 8 or not (0.05 <= factor <= 20):
                    continue
                if tip_day and ex > tip_day:
                    continue
                mask = dates < ex
                if not bool(mask.any()):
                    continue
                out.loc[mask, ["open", "high", "low", "close"]] = (
                    out.loc[mask, ["open", "high", "low", "close"]] * factor
                )
                official.add(ex)
                src = str(ev.get("source") or "")
                if src in OFFICIAL_EX_SRC:
                    notes.append(f"官方除權息 {ex} ×{factor:.4f}")
                else:
                    notes.append(f"跳空還原 {ex} ×{factor:.4f}")
            dates = out["date"].astype(str).str.replace("-", "", regex=False)
        except Exception:
            official = set()

    # 熱路徑：用 numpy 掃，不准每根 .iloc／.at 打 pandas。
    o = out["open"].to_numpy(dtype=float, copy=True)
    h = out["high"].to_numpy(dtype=float, copy=True)
    lo = out["low"].to_numpy(dtype=float, copy=True)
    c = out["close"].to_numpy(dtype=float, copy=True)
    vol = out["volume"].to_numpy(dtype=float, copy=True)
    date_arr = dates.to_numpy(dtype=str)

    def _scale_i(i: int, factor: float) -> None:
        o[i] *= factor
        h[i] *= factor
        lo[i] *= factor
        c[i] *= factor

    # 1) 單日 8～12 倍錯價（前後都在正常尺度）
    for i in range(1, n - 1):
        p, cur, nxt = float(c[i - 1] or 0), float(c[i] or 0), float(c[i + 1] or 0)
        if p <= 0 or cur <= 0 or nxt <= 0:
            continue
        if cur / p >= 8 and nxt / cur <= 0.15:
            factor = ((p + nxt) / 2.0) / cur
            _scale_i(i, factor)
            notes.append(f"修正 {date_arr[i]} 錯價×{1/factor:.0f}")
        elif cur / p <= 0.15 and nxt / cur >= 8:
            factor = ((p + nxt) / 2.0) / cur
            _scale_i(i, factor)
            notes.append(f"修正 {date_arr[i]} 錯價")

    # 2) 持續跳空：當天整根離開前收。只做還原，不准寫分割／減資／除權息。
    for i in range(1, n):
        day = str(date_arr[i] if i < len(date_arr) else "").replace("-", "")
        if day in official:
            continue
        p = float(c[i - 1] or 0)
        cur = float(c[i] or 0)
        hi = float(h[i] or 0)
        low_i = float(lo[i] or 0)
        vol_p = float(vol[i - 1] or 0)
        vol_c = float(vol[i] or 0)
        if p <= 0 or cur <= 0:
            continue
        r = cur / p
        down = r < 0.82 and hi < p * 0.86 and hi > 0
        up = r > 1.38 and low_i > p * 1.22
        mild_down = 0.72 <= r < 0.88 and hi < p * 0.92
        mild_up = 1.15 <= r <= 1.65 and low_i > p * 1.08
        if not (down or up or mild_down or mild_up):
            continue
        factor = cur / p
        if not (0.05 <= factor <= 20):
            continue
        # 量縮／量增與價格跳動同向時，較像分割或減資
        if vol_p > 0 and vol_c > 0:
            vr = vol_c / vol_p
            if factor > 1.1 and vr < 0.75:
                factor = round(factor)
            elif factor < 0.95 and vr > 1.25:
                inv = 1.0 / factor if factor > 0 else 1.0
                if abs(vr - inv) / max(inv, 1.0) < 0.45:
                    factor = round(factor, 2)
        o[:i] *= factor
        h[:i] *= factor
        lo[:i] *= factor
        c[:i] *= factor
        notes.append(f"跳空還原 {date_arr[i]} ×{factor:.4f}")
        if sid and db_path:
            try:
                from ex_rights import upsert_heuristic_event

                # 只給還原用；話筒除權／除息／分割不准寫啟發式
                upsert_heuristic_event(db_path, sid, day, factor, kind="啟發式")
                official.add(day)
            except Exception:
                pass

    out["open"] = o
    out["high"] = h
    out["low"] = lo
    out["close"] = c
    flat = (out["volume"] <= 0) & ((out["high"] - out["low"]).abs() <= 1e-8)
    out["is_halt"] = flat.fillna(False)
    if int(out["is_halt"].sum()) >= 2:
        notes.append(f"略過 {int(out['is_halt'].sum())} 根無量假K")
    return out, notes


# 還原／未還原近窗：跟表列 lookback 脫鉤。看太長會吃到啟發式跳空（非官方除權），
# 把舊谷底抬高 → 獲利假顯成貼月低（2383 lookback=40 → 7.6% 而非 cal60 23.2%）。
CAL60_RAW_NEAR_WINDOW = 20


def frame_for_cal60_profit(
    df: pd.DataFrame,
    db_path: str = None,
    *,
    lookback: int = CAL60_RAW_NEAR_WINDOW,
) -> pd.DataFrame:
    """海選／決策卡／資金輪動共用：算 cal60 獲利要用哪一套收盤。

    跟 get_decision_card 同一近窗判斷（固定 CAL60_RAW_NEAR_WINDOW＝20）：
    近窗還原前後相對差 <2% → 還原前（CaryBot／小額除息）；
    近窗出現大額除權／減資 → 還原後，避免新面額假顯 0%。
    不准用全歷史 rel.max()（會把 2383 這類卡上未還原獲利誤切成還原列）。
    """
    if df is None or getattr(df, "empty", True):
        return df
    raw = df.copy()
    close_raw = pd.to_numeric(raw["close"], errors="coerce")
    adj, _notes = normalize_ohlc(raw, db_path)
    adj_close = pd.to_numeric(adj["close"], errors="coerce")
    near = int(lookback or CAL60_RAW_NEAR_WINDOW)
    tail_n = min(max(near, 1), len(raw))
    # 呼叫端若誤傳表列 lookback（40），仍鎖近窗上限，避免假還原。
    tail_n = min(tail_n, int(CAL60_RAW_NEAR_WINDOW))
    tail_raw = close_raw.iloc[-tail_n:]
    denom = tail_raw.mask(tail_raw == 0)
    rel = ((adj_close.iloc[-tail_n:] - tail_raw).abs() / denom).fillna(0.0)
    if float(rel.max() or 0) < 0.02:
        out = df.copy()
        out["close"] = close_raw
        return out
    return adj


def _close_inside_ex_bar(raw_bars, ex_date: str, close: float) -> bool:
    """收盤還在官方除息／除權當日高低裡（息差帶，不是破底）。"""
    from ex_rights import close_inside_ex_bar

    return close_inside_ex_bar(raw_bars, ex_date, close)


def pink_warning_note(card: dict) -> str:
    """粉紅預警＝從最新一根往回連續 K20高的天數（滿 2 日才提紀律賣出，數字用實際連幾日）。"""
    n = int(card.get("k20_high_streak") or 0)
    if n <= 0:
        table = card.get("table")
        if table is not None and hasattr(table, "empty") and not table.empty:
            for a in table["預警"].tolist():
                if str(a) == "K20高":
                    n += 1
                else:
                    break
    if n >= 2:
        return f"已經連 {n} 天貼在高檔，先不要追。有持股考慮先出"
    if n == 1:
        return "剛貼到高檔，先看、先別追"
    return ""


def live_card_memo_bucket(live_quote: Optional[dict]):
    """決策卡快取鍵：同一張盤中快照才可重用。

    只看收盤價會在均價沒變、累計量已增加時，把舊量配上新查詢。
    收／高／低／量／報價時間一起進鍵，價與末日 K 與量才是同一張。
    """
    if not isinstance(live_quote, dict):
        return None

    def _r(*keys: str, nd: int = 4):
        for key in keys:
            if key not in live_quote or live_quote.get(key) in (None, ""):
                continue
            try:
                v = float(live_quote.get(key))
            except (TypeError, ValueError):
                continue
            if v != v:
                continue
            return round(v, nd)
        return None

    close = _r("close", "price", "last")
    if not close:
        return None
    return (
        close,
        _r("high"),
        _r("low"),
        _r("volume"),
        str(live_quote.get("update_time") or ""),
    )


class NavigatorEngine:
    """WayneBot 買低賣高決策卡、多空溫度計與雙綠脫離海選引擎"""

    # 同檔連按：鍵含 as_of／同一張 live 快照，短 TTL；不准跨日或跨現價重用舊卡。
    _CARD_MEMO: dict = {}
    _CARD_MEMO_TTL_S = 45.0
    _CARD_MEMO_MAX = 64

    def __init__(self, db_path: str = DB_PATH):
        self.db_path = db_path

    @classmethod
    def clear_card_memo(cls) -> None:
        cls._CARD_MEMO.clear()

    @classmethod
    def _card_memo_get(cls, key: tuple):
        hit = cls._CARD_MEMO.get(key)
        if not hit:
            return None
        ts, payload = hit
        if time.monotonic() - float(ts) > cls._CARD_MEMO_TTL_S:
            cls._CARD_MEMO.pop(key, None)
            return None
        return copy.deepcopy(payload)

    @classmethod
    def _card_memo_put(cls, key: tuple, card: dict) -> None:
        if not isinstance(card, dict) or card.get("error"):
            return
        memo = cls._CARD_MEMO
        if len(memo) >= cls._CARD_MEMO_MAX:
            # 丟掉最舊一筆
            oldest = min(memo.items(), key=lambda kv: float(kv[1][0]))
            memo.pop(oldest[0], None)
        memo[key] = (time.monotonic(), copy.deepcopy(card))

    @staticmethod
    def _calc_rolling_rank(
        series: pd.Series,
        window: int = 120,
        closes: pd.Series | None = None,
        turnovers: pd.Series | None = None,
    ) -> list:
        from decision_card_signals import calc_volume_rank

        vals = series.tolist()
        cls = closes.tolist() if closes is not None else None
        tns = turnovers.tolist() if turnovers is not None else None
        ranks = []
        for i in range(len(vals)):
            start = max(0, i - window + 1)
            sub_v = vals[start : i + 1]
            sub_c = cls[start : i + 1] if cls else None
            sub_t = tns[start : i + 1] if tns else None
            ranks.append(calc_volume_rank(sub_v, window, closes=sub_c, turnovers=sub_t))
        return ranks

    def get_decision_card(
        self,
        stock_id: str,
        lookback: int = 20,
        merge_live: bool = True,
        live_quote: Optional[dict] = None,
        as_of: Optional[str] = None,
    ) -> dict:
        """產出單一標的的買低賣高決策卡。庫內只用到最後完整收盤日；盤中今日 K 僅 MIS 合併、不寫庫。

        as_of：釘死某一完整交易日（YYYYMMDD）。驗收／對卡用；有指定就不合併即時列。
        """
        from quote_integrity import db_as_of_trading_date

        cap = str(as_of or "").replace("-", "")[:8]
        if len(cap) == 8:
            db_as_of = cap
            merge_live = False
        else:
            db_as_of = db_as_of_trading_date(self.db_path)
        live_bucket = live_card_memo_bucket(live_quote) if merge_live else None
        memo_key = (
            os.path.abspath(str(self.db_path or "")),
            str(stock_id),
            int(lookback),
            str(db_as_of or ""),
            bool(merge_live),
            live_bucket,
        )
        cached = self._card_memo_get(memo_key)
        if cached is not None:
            return cached
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.execute("PRAGMA busy_timeout=10000;")
        df = pd.read_sql_query("""
            SELECT date, stock_name, open, high, low, close, volume, turnover_k, pct_change as change_pct
            FROM daily_quotes
            WHERE stock_id = ?
            ORDER BY date DESC LIMIT 520;
        """, conn, params=(stock_id,))
        quote_source = "daily_quotes"
        if len(df) < 5:
            try:
                from emerging_quotes import load_stock_bars

                em = load_stock_bars(self.db_path, stock_id, 520)
            except Exception:
                em = None
            if em is not None and len(em) >= 5:
                df = em
                quote_source = "emerging_quotes"
                # 興櫃現價走櫃買／Yahoo；沒有 live_quote 才關掉合併，不准硬套上市櫃 MIS。
                if live_quote is None:
                    merge_live = False
                if len(str(cap)) != 8:
                    em_max = str(df["date"].astype(str).str.replace("-", "", regex=False).max() or "")[:8]
                    listed_as_of = str(db_as_of or "").replace("-", "")[:8]
                    if len(em_max) == 8:
                        # 盤中今日均價／超前上市完整日 → 不准當官方 as_of
                        try:
                            from trading_calendar import is_official_daily_bar

                            em_ok = bool(is_official_daily_bar(em_max, emerging=True))
                        except Exception:
                            em_ok = False
                        if em_ok and (not listed_as_of or em_max <= listed_as_of):
                            db_as_of = em_max
                        elif listed_as_of:
                            db_as_of = listed_as_of
                        elif em_ok:
                            db_as_of = em_max
                        # else：保留原 db_as_of（可能空），截斷時不認未收 em_max
        conn.close()

        if len(df) < 5:
            return {"error": f"標的 {stock_id} 歷史資料不足"}

        df = df.iloc[::-1].reset_index(drop=True)
        if db_as_of:
            dnorm = df["date"].astype(str).str.replace("-", "", regex=False)
            df = df[dnorm <= str(db_as_of)].reset_index(drop=True)
        if len(df) < 5:
            return {"error": f"標的 {stock_id} 歷史資料不足"}

        df["stock_id"] = str(stock_id)
        try:
            from live_quote import append_live_bar

            df = append_live_bar(
                df,
                str(stock_id),
                market="EM" if quote_source == "emerging_quotes" else "",
                merge_live=merge_live,
                live_quote=live_quote,
            )
        except Exception:
            pass
        close_raw = df["close"].astype(float).copy()
        open_raw = df["open"].astype(float).copy() if "open" in df.columns else close_raw
        high_raw = df["high"].astype(float).copy() if "high" in df.columns else close_raw
        low_raw = df["low"].astype(float).copy() if "low" in df.columns else close_raw
        live_time = ""
        live_source = ""
        is_live = False
        if "is_live" in df.columns and bool(df["is_live"].iloc[-1]):
            is_live = True
            live_time = str(df["_live_time"].iloc[-1] or "") if "_live_time" in df.columns else ""
            if live_quote:
                live_source = str(live_quote.get("source") or "")
            elif "_live_source" in df.columns:
                live_source = str(df["_live_source"].iloc[-1] or "")
        raw_for_ex = df.copy()
        if "is_live" in raw_for_ex.columns:
            raw_for_ex = raw_for_ex[~raw_for_ex["is_live"].fillna(False).astype(bool)]
        keep = [c for c in ("date", "open", "high", "low", "close") if c in raw_for_ex.columns]
        raw_for_ex = raw_for_ex[keep].tail(40)
        # 興櫃日均價波動大、無上市櫃除權息語意：不准跳空還原把歷史乘歪。
        # 只標無量停價列，保留官方開高低收量原值。
        if quote_source == "emerging_quotes":
            df = df.copy()
            for col in ("open", "high", "low", "close", "volume"):
                if col in df.columns:
                    df[col] = pd.to_numeric(df[col], errors="coerce")
            if "volume" not in df.columns:
                df["volume"] = 0.0
            else:
                df["volume"] = df["volume"].fillna(0.0)
            flat = (df["volume"] <= 0) & ((df["high"] - df["low"]).abs() <= 1e-8)
            df["is_halt"] = flat.fillna(False)
            xq_notes: list = []
            if int(df["is_halt"].sum()) >= 2:
                xq_notes.append(f"略過 {int(df['is_halt'].sum())} 根無量停價")
        else:
            df, xq_notes = normalize_ohlc(df, self.db_path)
        # 小額除息不要改高低卡 20 日表（6770 8/27 除息 0.23 元，Cary 仍寫 70.20）。
        # 大額除權／減資才用還原列，避免 6669 那種 7800／-200%。
        # 近窗判斷必須跟 frame_for_cal60_profit 同一把（固定 20 根），不准綁表列
        # lookback：lookback=40 會吃到更早的啟發式跳空（2383 20260803 ×1.1541），
        # 把 7/29 官方 4100 抬成 ~4732 → 獲利假顯 7.6%（真 cal60＝23.2%）。
        raw_px = close_raw.astype(float)
        adj_px = df["close"].astype(float)
        # 還原後高低先留著：小額息表改 raw 後，60 窗若仍撞到更早的大額除權（6669 7800），
        # 顯示高／低要能回到這套還原列，不准再讀已被蓋掉的 df["high"]。
        adj_high_keep = df["high"].astype(float).copy()
        adj_low_keep = df["low"].astype(float).copy()
        near_n = min(int(CAL60_RAW_NEAR_WINDOW), len(df))
        tail_raw = raw_px.iloc[-near_n:]
        tail_adj = adj_px.iloc[-near_n:]
        denom = tail_raw.mask(tail_raw == 0)
        rel = ((tail_adj - tail_raw).abs() / denom).fillna(0.0)
        use_raw_table = float(rel.max() or 0) < 0.02
        px = raw_px if use_raw_table else adj_px
        if use_raw_table:
            # 小額除息：表用還原前；開高低收／大字必須同一把，不准 tip 走還原、表走原價
            df = df.copy()
            df["close"] = close_raw.to_numpy()
            df["open"] = open_raw.to_numpy()
            df["high"] = high_raw.to_numpy()
            df["low"] = low_raw.to_numpy()
            df["_adj_high"] = adj_high_keep.to_numpy()
            df["_adj_low"] = adj_low_keep.to_numpy()
        else:
            df = df.copy()
            df["_adj_high"] = adj_high_keep.to_numpy()
            df["_adj_low"] = adj_low_keep.to_numpy()
        close_s = px.where(~df["is_halt"]) if "is_halt" in df.columns else px
        df["ma20"] = close_s.rolling(20, min_periods=1).mean()
        df["ma60"] = close_s.rolling(60, min_periods=1).mean()
        df["_table_close"] = px
        from decision_card_signals import (
            TEMP_ATH_WATCH,
            _in_board_session,
            alert_tag,
            cal60_profit_bundle,
            card_daily_stance,
            card_regime_label,
            compute_card_temperature,
            display_prev_close_for_card,
            hi_lo_tag,
            monthly_stage_from_ohlc,
            profit_floor_at,
            relative_buy_kind,
            resolve_daily_change_pct,
            taipei_now,
            format_card_query_stamp,
            volume_headline_rank,
        )
        generated_at = taipei_now().strftime("%Y-%m-%d %H:%M:%S")
        emerging_board = quote_source == "emerging_quotes"
        if is_live and not _in_board_session(taipei_now(), emerging=emerging_board):
            # 興櫃 15:00 前仍盤中；不准用上市櫃 13:30 把現價清掉。
            is_live = False

        # 獲利：近 60 曆日收盤低（貼 20 日低不歸零）。
        # 小額除息 → 還原前收盤（CaryBot）；大額除權／減資時表已切還原列（use_raw_table
        # 為假，如 6669 20260902 ×0.3353），獲利必須跟表同一套 px，否則未還原低點
        # 被新面額當成「新 60 低」→ 假 0%／0.x%，跟上方還原「距60低」對不上。
        profit_src = df.copy()
        profit_src["close"] = px.reindex(df.index).astype(float)
        cal60_floors, profit_pct = cal60_profit_bundle(profit_src)
        df["profit_pct"] = profit_pct
        cal60_low = float(cal60_floors[-1]) if len(cal60_floors) else 0.0
        profit_floor = profit_floor_at(profit_src, -1, cal60_lows=cal60_floors)
        # 高低點／溫度／預警仍用收盤，不改讀盤中高低。還原表也不准改走調整後收盤，
        # 否則 20 日高／低會離開官方收盤窗（4739 的 92.4／74.8）。
        hl_src = close_raw.where(~df["is_halt"]) if "is_halt" in df.columns else close_raw
        from rolling_hl import close_rolling_high_low

        df["high_5"] = hl_src.rolling(5, min_periods=1).max()
        df["low_5"] = hl_src.rolling(5, min_periods=1).min()
        df["high_10"] = hl_src.rolling(10, min_periods=1).max()
        df["low_10"] = hl_src.rolling(10, min_periods=1).min()
        # 20 日高／低與連動雷達同一函式（收盤窗，含今日）
        hi20_s, lo20_s = close_rolling_high_low(hl_src, window=20, include_today=True)
        df["high_20"] = hi20_s
        df["low_20"] = lo20_s
        df["high_60"] = hl_src.rolling(60, min_periods=1).max()
        df["low_60"] = hl_src.rolling(60, min_periods=1).min()
        df["ma60_hl"] = hl_src.rolling(60, min_periods=1).mean()
        # 120／240／480 必須湊滿窗才標；用 40 根冒充 240 低＝假資料（興櫃短史全印同一價）。
        df["low_120"] = hl_src.rolling(120, min_periods=120).min()
        df["low_240"] = hl_src.rolling(240, min_periods=240).min()
        df["low_480"] = hl_src.rolling(480, min_periods=480).min()
        df["high_120"] = hl_src.rolling(120, min_periods=120).max()
        df["high_240"] = hl_src.rolling(240, min_periods=240).max()
        df["high_480"] = hl_src.rolling(480, min_periods=480).max()
        df["bias_monthly"] = (((px - df["ma20"]) / df["ma20"]) * 100.0).round(1)
        df["vol_rank_120"] = self._calc_rolling_rank(
            df["volume"], window=120, closes=close_s,
            turnovers=df["turnover_k"] if "turnover_k" in df.columns else None,
        )
        df["vol_rank_480"] = self._calc_rolling_rank(
            df["volume"], window=480, closes=close_s,
            turnovers=df["turnover_k"] if "turnover_k" in df.columns else None,
        )
        df["vol_rank_60"] = self._calc_rolling_rank(
            df["volume"], window=60, closes=close_s,
            turnovers=df["turnover_k"] if "turnover_k" in df.columns else None,
        )

        hl_tags, alert_tags, temp_nums = [], [], []
        for i in range(len(df)):
            if bool(df["is_halt"].iloc[i]):
                hl_tags.append("No")
                alert_tags.append("No")
                temp_nums.append(0.0)
                continue
            c = float(close_raw.iloc[i])
            h20, l20 = float(df["high_20"].iloc[i]), float(df["low_20"].iloc[i])
            h10, l10 = float(df["high_10"].iloc[i]), float(df["low_10"].iloc[i])
            h5, l5 = float(df["high_5"].iloc[i]), float(df["low_5"].iloc[i])
            l60 = float(df["low_60"].iloc[i])
            h60_i = float(df["high_60"].iloc[i])
            bias = float(df["bias_monthly"].iloc[i])
            ma60_raw = df["ma60_hl"].iloc[i] if "ma60_hl" in df.columns else df["ma60"].iloc[i]
            try:
                ma60_i = float(ma60_raw or 0)
                if ma60_i != ma60_i:
                    ma60_i = 0.0
            except (TypeError, ValueError):
                ma60_i = 0.0
            t = compute_card_temperature(
                c, h20, l20, bias, high60=h60_i, low60=l60, ma60=ma60_i
            )
            temp_nums.append(t)
            hl_tags.append(hi_lo_tag(c, h20, h10, h5, l20, l10, l5))
            if c <= l60 * 1.005:
                alert_tags.append("60低")
            else:
                hh, ll = h20, l20
                rsv_i = ((c - ll) / (hh - ll) * 100.0) if hh > ll else 50.0
                alert_tags.append(
                    alert_tag(
                        c,
                        low60=l60,
                        high20=h20,
                        low20=l20,
                        bias_monthly=bias,
                        rsv=rsv_i,
                    )
                )

        temps = [f"{x:.1f} °C" if x > 0 else "—" for x in temp_nums]
        trend_labels, trend_notes = compute_temp_trend_labels(
            temp_nums, closes=[float(x) for x in px.tolist()]
        )
        df["獲利"] = [f"{p:.1f}%" if pd.notna(p) else "—" for p in df["profit_pct"]]
        df["高低"] = hl_tags
        df["預警"] = alert_tags
        df["溫度計"] = temps
        df["升降"] = trend_labels
        df["升降註"] = trend_notes
        df["temp_num"] = temp_nums
        df["月乖離"] = [f"{b:+.1f}%" for b in df["bias_monthly"]]
        df["120日量"] = [
            f"第{int(r)}名" if _finite_num(r) is not None else "—" for r in df["vol_rank_120"]
        ]

        latest = df.iloc[-1]
        prev_close = 0.0
        real_c = df.loc[~df["is_halt"], "close"] if "is_halt" in df.columns else df["close"]
        if len(real_c) >= 2:
            prev_close = float(real_c.iloc[-2] or 0)
        y_close = float(latest.get("yesterday_close") or 0) if is_live else 0.0
        raw_pct = latest.get("change_pct")
        stored_pct = None
        if raw_pct is not None and not pd.isna(raw_pct):
            try:
                stored_pct = float(raw_pct)
                if stored_pct != stored_pct:
                    stored_pct = None
            except (TypeError, ValueError):
                stored_pct = None
        chg = resolve_daily_change_pct(
            float(latest["close"]),
            stored_pct=stored_pct,
            yesterday_close=y_close,
            prev_close=prev_close,
            prefer_stored=not is_live,
        )
        if is_live and y_close > 0:
            # 盤中昨收＝報價源 yesterday_close，與漲跌點／％同源；不准用庫內上一根蓋掉
            prev_close = float(y_close)
        elif not is_live:
            prev_close = display_prev_close_for_card(
                float(latest["close"]),
                stored_pct=stored_pct,
                bar_prev_close=float(prev_close or 0),
            )
        # 決策卡高／低：N 根「收盤」（南亞範本：20 日低是 165 不是日曆窗的 180）
        h10, h20, h60 = _pos_px(latest["high_10"]), _pos_px(latest["high_20"]), _pos_px(latest["high_60"])
        l10, l20, l60 = _pos_px(latest["low_10"]), _pos_px(latest["low_20"]), _pos_px(latest["low_60"])
        close_now = float(latest["close"] or 0)
        hl_display_adjusted = False
        adj_hi_s = None
        adj_lo_s = None
        if close_now > 0 and h60 > close_now * 1.6:
            # 近窗小額息用 raw 表時，60 窗仍可能吃到更早的大額除權（6669 7800）。
            # 顯示高／低必須改走還原後 high/low，不准讀已被 raw 覆蓋的 high。
            hl_display_adjusted = True
            adj_hi_s = df["_adj_high"].astype(float) if "_adj_high" in df.columns else df["high"].astype(float)
            adj_lo_s = df["_adj_low"].astype(float) if "_adj_low" in df.columns else df["low"].astype(float)
            if "is_halt" in df.columns:
                adj_hi_s = adj_hi_s.where(~df["is_halt"])
                adj_lo_s = adj_lo_s.where(~df["is_halt"])
            h10 = float(adj_hi_s.rolling(10, min_periods=1).max().iloc[-1])
            h20 = float(adj_hi_s.rolling(20, min_periods=1).max().iloc[-1])
            h60 = float(adj_hi_s.rolling(60, min_periods=1).max().iloc[-1])
            l10 = float(adj_lo_s.rolling(10, min_periods=1).min().iloc[-1])
            l20 = float(adj_lo_s.rolling(20, min_periods=1).min().iloc[-1])
            l60 = float(adj_lo_s.rolling(60, min_periods=1).min().iloc[-1])

        def _dist_h(h):
            # 自 N 日高回檔％＝(收−高)÷高×100；不准÷收（2383 會把 −33.6% 算成 −50.7%）
            c = float(latest["close"])
            hv = float(h)
            return round((c - hv) / hv * 100.0, 1) if hv else 0.0

        def _dist_l(lo):
            lo = float(lo)
            return round((float(latest["close"]) - lo) / lo * 100.0, 1) if lo else 0.0

        space_20 = int(round((h20 - l20) / l20 * 100.0)) if l20 else 0
        space_60 = int(round((h60 - l60) / l60 * 100.0)) if l60 else 0
        ma60s = 0.0
        if len(df) >= 8:
            from decision_card_signals import compute_ma60s

            m0 = _pos_px(latest["ma60"])
            m7 = _pos_px(df["ma60"].iloc[-8])
            ma60s = compute_ma60s(m0, m7, float(latest["close"] or 0))
        qty60 = qty60_lots_from_series(df.loc[~df["is_halt"], "volume"].tail(60))
        badges = []
        if quote_source == "emerging_quotes":
            badges.append("興櫃官方日均價")
        if is_live:
            try:
                from live_quote import board_session_label

                clock = live_time[:5] if live_time else ""
                tag = board_session_label(live_time, emerging=emerging_board)
                badges.append(f"{tag} {clock}".strip() if clock else tag)
            except Exception:
                badges.append("盤中 " + (live_time[:5] if live_time else "即時"))
        if (not use_raw_table) and any("官方除權息" in x for x in xq_notes):
            badges.append("已除權還原")
        vr480 = int(latest["vol_rank_480"])
        vr120 = int(latest["vol_rank_120"])
        vr60 = int(latest["vol_rank_60"])
        vol_lab, vol_n = volume_headline_rank(vr480, vr120, vr60)
        if vol_n <= 10:
            badges.append(f"{vol_lab}第 {vol_n} 名")
        if vol_lab != "120日量" and vr120 != vol_n:
            badges.append(f"120日第 {vr120} 名")
        if float(latest["close"]) >= float(h20) * 0.998:
            badges.append("創20日新高")
        h120 = float(latest["high_120"]) if pd.notna(latest.get("high_120")) else 0.0
        h240 = float(latest["high_240"]) if pd.notna(latest.get("high_240")) else 0.0
        h480 = float(latest["high_480"]) if pd.notna(latest.get("high_480")) else 0.0
        l120 = _pos_px(latest["low_120"] if pd.notna(latest.get("low_120")) else 0.0)
        l240 = _pos_px(latest["low_240"] if pd.notna(latest.get("low_240")) else 0.0)
        l480 = _pos_px(latest["low_480"] if pd.notna(latest.get("low_480")) else 0.0)
        if hl_display_adjusted and adj_lo_s is not None:
            # 長窗低點也要同一套還原，否則 l120(raw) > l60(adj) 會倒掛
            if int(adj_lo_s.notna().sum()) >= 120:
                l120 = _pos_px(adj_lo_s.rolling(120, min_periods=120).min().iloc[-1])
            if int(adj_lo_s.notna().sum()) >= 240:
                l240 = _pos_px(adj_lo_s.rolling(240, min_periods=240).min().iloc[-1])
            if int(adj_lo_s.notna().sum()) >= 480:
                l480 = _pos_px(adj_lo_s.rolling(480, min_periods=480).min().iloc[-1])
        c0 = float(latest["close"])
        if h480 and c0 >= h480 * 0.998:
            badges.append("創480日新高")
        elif h240 and c0 >= h240 * 0.998:
            badges.append("創240日新高")
        elif h120 and c0 >= h120 * 0.998:
            badges.append("創120日新高")
        last_temp = float(temp_nums[-1] or 0) if temp_nums else 0.0
        ath_now = bool(
            (h480 and c0 >= h480 * 0.998)
            or (h240 and c0 >= h240 * 0.998)
            or (h120 and c0 >= h120 * 0.998)
        )
        if ath_now and last_temp >= TEMP_ATH_WATCH:
            badges.append("溫度≥80注意")
        if trend_notes and str(trend_notes[-1] or "") == "價溫背離":
            badges.append("價溫背離少追")
        if l480 and c0 <= l480 * 1.002:
            badges.append("創480日新低")
        elif l240 and c0 <= l240 * 1.002:
            badges.append("創240日新低")
        elif l120 and c0 <= l120 * 1.002:
            badges.append("創120日新低")
        elif l480 and c0 <= l480 * 1.02:
            badges.append("近480日低")
        elif l240 and c0 <= l240 * 1.02:
            badges.append("近240日低")
        elif l120 and c0 <= l120 * 1.02:
            badges.append("近120日低")
        if qty60 < 900:
            badges.append("60日均量過小")
        if space_60 and space_60 < 16:
            badges.append("60日區間過小")
        if len(df) >= 40:
            lo21 = _pos_px(df["low_60"].iloc[-21])
            hi21 = _pos_px(df["high_60"].iloc[-21])
            sp_prev = int(round((hi21 - lo21) / lo21 * 100.0)) if lo21 else 0
            if space_60 and sp_prev and space_60 >= sp_prev + 6:
                badges.append("波動放大")
        try:
            stage_src = df["close"].where(~df["is_halt"]) if "is_halt" in df.columns else df["close"]
            monthly_kind, monthly_stage, monthly_short = monthly_stage_from_ohlc(
                df["date"].tolist(), stage_src.tolist()
            )
        except Exception:
            monthly_kind, monthly_stage, monthly_short = "", "", ""
        regime = card_regime_label(
            float(latest["close"]),
            float(latest["ma20"] or latest["close"]),
            float(latest["ma60"] or latest["ma20"] or latest["close"]),
            space_60=float(space_60 or 0),
            monthly_kind=monthly_kind,
        )
        if regime == "整理格局":
            try:
                from screening_engine import _regime_label as _screen_regime

                sr = _screen_regime(
                    {
                        "close": float(latest["close"]),
                        "ma20": float(latest["ma20"] or 0),
                        "ma60": float(latest["ma60"] or 0),
                        "low20": float(l20),
                        "d20": float(_dist_l(l20)) if l20 else 0,
                    }
                )
                if sr in ("空頭排列", "弱勢破底", "月線下整理"):
                    regime = "空頭整理" if sr == "月線下整理" else sr
            except Exception:
                pass
        badges.append(regime)
        if monthly_stage:
            badges.append(monthly_stage)
        # 高低／均線略過無量日；20 日表要含官方無量交易日，否則冷門／KY 會跳 9/2、9/3。
        table_src = df
        table = table_src.tail(lookback)[
            [
                "date", "_table_close", "獲利", "高低", "預警", "溫度計", "升降", "升降註", "月乖離", "120日量",
                "profit_pct", "bias_monthly", "vol_rank_120", "temp_num",
            ]
            + (["vol_rank_480"] if "vol_rank_480" in table_src.columns else [])
        ].iloc[::-1].rename(columns={"_table_close": "close"})
        last_tbl = table.iloc[0] if len(table) else None
        if last_tbl is not None:
            near_high = False
            try:
                near_high = float(_dist_h(h20)) >= -1.5
            except (TypeError, ValueError):
                near_high = False
            prev_p = None
            if len(table) >= 2:
                try:
                    prev_p = float(table.iloc[1].get("profit_pct") or 0)
                except (TypeError, ValueError):
                    prev_p = None
            rel_kind, rel_txt = relative_buy_kind(
                profit_pct=float(last_tbl.get("profit_pct") or 0),
                hl=str(last_tbl.get("高低") or ""),
                alert=str(last_tbl.get("預警") or ""),
                prev_profit_pct=prev_p,
            )
            # 與高低卡同一套公式：剛離零／貼零觀察掛面（不是新買訊規則）
            if rel_kind == "just_left" and "獲利剛離零" not in badges:
                badges.insert(0, "獲利剛離零")
            elif rel_kind == "at_floor" and "獲利貼零觀察" not in badges:
                badges.insert(0, "獲利貼零觀察")
            stance, stance_kind = card_daily_stance(
                profit_pct=float(last_tbl.get("profit_pct") or 0),
                alert=str(last_tbl.get("預警") or ""),
                hl=str(last_tbl.get("高低") or ""),
                temp=float(last_tbl.get("temp_num") or 0),
                trend_note=str(last_tbl.get("升降註") or ""),
                bias=float(last_tbl.get("bias_monthly") or 0),
                badges=badges,
                near_high=near_high,
                prev_profit_pct=prev_p,
            )
        else:
            stance, stance_kind = "今天先看表，先等", "wait"
            rel_kind, rel_txt = "", ""
        try:
            from judge_tape import remember_rows

            remember_rows(
                self.db_path,
                "lookup",
                [
                    {
                        "stock_id": str(stock_id),
                        "stock_name": str(latest.get("stock_name") or ""),
                        "close": float(latest.get("close") or 0),
                        "profit_pct": (
                            float(last_tbl.get("profit_pct") or 0)
                            if last_tbl is not None
                            else None
                        ),
                        "rel_kind": rel_kind,
                        "stance": stance_kind,
                    }
                ],
                as_of=str(latest.get("date") or ""),
                pick=str(rel_kind or stance_kind or ""),
            )
        except Exception:
            pass
        query_date, query_clock = format_card_query_stamp(
            is_live=is_live,
            latest_date=latest["date"],
            generated_at=generated_at,
            quote_source=quote_source,
            stock_id=str(stock_id or ""),
            db_path=self.db_path,
        )
        streak = 0
        for a in reversed(alert_tags):
            if a == "K20高":
                streak += 1
            else:
                break
        next_event = ""
        try:
            from ex_rights import nearest_event_label

            next_event = nearest_event_label(str(stock_id), self.db_path) or ""
        except Exception:
            next_event = ""
        industry = ""
        asset_type = ""
        etf_kind = ""
        try:
            from universe import card_asset_type, card_industry_label, etf_card_kind_label

            industry = card_industry_label(str(stock_id), self.db_path)
            asset_type = card_asset_type(str(stock_id), self.db_path)
            etf_kind = etf_card_kind_label(asset_type, str(stock_id))
        except Exception:
            industry = ""
            asset_type = ""
            etf_kind = ""
        listing = ""
        try:
            from universe import listing_industry_face

            listing = listing_industry_face(
                str(stock_id), self.db_path, quote_source=quote_source
            )
        except Exception:
            listing = ""
        fine_industry = ""
        try:
            from industry_fine import load_cached_fine_industry, membership_face
            from universe import stock_is_emerging

            if str(listing or "").startswith("興櫃") or stock_is_emerging(
                str(stock_id), self.db_path, quote_source=quote_source
            ):
                fine_industry = ""
            else:
                rec = (load_cached_fine_industry(self.db_path, [str(stock_id)]) or {}).get(
                    str(stock_id)
                ) or {}
                chain = str(rec.get("chain") or "").strip()
                mem = membership_face(str(stock_id), chain=chain)
                # 標題列 listing 已含跨族／最細標時不再貼一次。「其他」不當產業鏈備援。
                if mem and mem in str(listing or ""):
                    fine_industry = ""
                else:
                    fine_industry = mem
        except Exception:
            fine_industry = ""
        raw_name = str(latest.get("stock_name") or "")
        try:
            from universe import (
                looks_like_yahoo_english_name,
                official_stock_name,
                prefer_display_stock_name,
            )

            face_name = prefer_display_stock_name(raw_name, "", stock_id)
            # Yahoo 英文長名、或合併後只剩代號：再查官方中文，不准高低卡標題變 2330
            if looks_like_yahoo_english_name(raw_name) or face_name == str(stock_id):
                face_name = prefer_display_stock_name(
                    official_stock_name(str(stock_id), self.db_path), "", stock_id
                ) or face_name
        except Exception:
            face_name = raw_name or str(stock_id)
        ex_gap_note = ""
        ex_gap_label = ""
        try:
            from ex_rights import recent_ex_face

            face = recent_ex_face(
                str(stock_id),
                self.db_path,
                str(latest.get("date") or ""),
                raw_for_ex,
                voice="card",
            )
            ex_gap_note = str(face.get("note") or "").strip()
            ex_gap_label = str(face.get("label") or "").strip()
            if ex_gap_label and ex_gap_label not in badges:
                badges.insert(0, ex_gap_label)
            exd = str(face.get("ex_date") or "")
            if ex_gap_label and _close_inside_ex_bar(raw_for_ex, exd, float(latest["close"])):
                # 除息把原柱 20 低印在除息日，收還在當日高低裡＝息差不是破底
                badges = [b for b in badges if b != "弱勢破底"]
            if ex_gap_label and "除息" in ex_gap_label and "除權息" not in ex_gap_label:
                badges = ["已除息還原" if b == "已除權還原" else b for b in badges]
        except Exception:
            import logging

            logging.getLogger("WayneBot.Navigator").exception(
                "官方除息除權面失敗 sid=%s", stock_id
            )
            ex_gap_note = ""
            ex_gap_label = ""
        payload = {
            "stock_id": str(stock_id),
            "stock_name": face_name,
            "industry": industry,
            "fine_industry": fine_industry,
            "listing": listing,
            "asset_type": asset_type,
            "etf_kind": etf_kind,
            "next_event": next_event,
            "ex_gap_note": ex_gap_note,
            "ex_gap_label": ex_gap_label,
            "news_label": "",
            "quote_source": quote_source,
            "latest_date": latest["date"],
            "db_as_of": db_as_of,
            "is_live": is_live,
            "live_time": live_time,
            "live_source": live_source,
            "generated_at": generated_at,
            "query_date": query_date,
            "query_clock": query_clock,
            "close": float(latest["close"]),
            "change_pct": chg,
            "h10": h10, "dist_h10": _dist_h(h10),
            "h20": h20, "dist_h20": _dist_h(h20),
            "h60": h60, "dist_h60": _dist_h(h60),
            "l10": l10, "dist_l10": _dist_l(l10),
            "l20": l20, "dist_l20": _dist_l(l20),
            "l60": l60, "dist_l60": _dist_l(l60),
            "l120": l120 or None, "dist_l120": _dist_l(l120) if l120 else None,
            "l240": l240 or None, "dist_l240": _dist_l(l240) if l240 else None,
            "l480": l480 or None, "dist_l480": _dist_l(l480) if l480 else None,
            "space_20": space_20,
            "space_60": space_60,
            "temp_c": latest["溫度計"],
            "ma20": float(latest["ma20"]),
            "ma60": float(latest["ma60"] or 0),
            "ma60s": ma60s,
            "qty60": int(qty60),
            "xq_notes": xq_notes,
            "cal60_low": round(cal60_low, 2),
            "profit_floor": round(profit_floor, 2),
            "gain_pct": round(float(latest["profit_pct"]), 1) if pd.notna(latest.get("profit_pct")) else 0.0,
            "k20_high_streak": streak,
            "vol_rank": vr120,
            "vol_rank_480": vr480,
            "vol_rank_60": vr60,
            "prev_close": float(prev_close or 0),
            "badges": badges,
            "open": float(latest.get("open") or 0),
            "high": float(latest.get("high") or 0),
            "low": float(latest.get("low") or 0),
            "volume": float(latest.get("volume") or 0),
            "bias_monthly": float(latest.get("bias_monthly") or 0),
            "stance": stance,
            "stance_kind": stance_kind,
            "relative_buy_kind": rel_kind,
            "relative_buy_note": rel_txt,
            "monthly_stage": monthly_stage,
            "monthly_stage_kind": monthly_kind,
            "monthly_stage_short": monthly_short,
            "table": table,
            "_ohlc": df,
        }
        try:
            from sell_discipline import attach_sell

            attach_sell(payload, hl_tags, trend_labels)
        except Exception:
            pass
        try:
            from hold_prior_wave import attach_hold_prior_wave

            attach_hold_prior_wave(
                payload,
                df["date"].tolist(),
                high_raw.tolist(),
                low_raw.tolist(),
                df["volume"].tolist() if "volume" in df.columns else None,
            )
        except Exception:
            pass
        try:
            from undervalue_sync import attach_undervalue_lookup_badge
            from vol_chip_exchange_observe import attach_vol_chip_exchange_observe

            # 爆量換手：只默默落檔，不上徽章。低估名單★／☆：查股面可見（估值≠買訊）。
            attach_vol_chip_exchange_observe(payload, self.db_path, stock_id)
            attach_undervalue_lookup_badge(payload, self.db_path, stock_id)
        except Exception:
            pass
        try:
            from decision_card_signals import attach_kotei_note

            attach_kotei_note(
                payload,
                df["date"].tolist(),
                px.tolist(),
                df["high"].astype(float).tolist(),
            )
        except Exception:
            pass
        try:
            attach_etf_price_nav(payload, self.db_path)
        except Exception:
            pass
        try:
            from money_flow import attach_industry_flow

            attach_industry_flow(payload, self.db_path, ymd=str(as_of or ""))
        except Exception:
            pass
        # 靜默：盤中亮剛離零買點標 → 記 hit；收盤另軌對質。失敗不擋出卡。
        try:
            from intraday_leave_zero_verify import maybe_note_from_card

            maybe_note_from_card(self.db_path, payload)
        except Exception:
            pass
        payload["db_path"] = self.db_path
        self._card_memo_put(memo_key, payload)
        return payload

    def scan_double_green_breakout(self) -> list:
        """全市場海選：【雙綠脫離】波段黃金買點（leave_zero）轉折股"""
        conn = sqlite3.connect(self.db_path)
        cur = conn.cursor()
        cur.execute("SELECT stock_id, stock_name FROM stock_universe WHERE is_active=1;")
        stocks = cur.fetchall()
        conn.close()

        screened = []
        for sid, sname in stocks:
            card = self.get_decision_card(sid, lookback=5)
            if "error" in card or card["table"].empty:
                continue

            ht = card["table"].iloc[::-1].reset_index(drop=True)
            if len(ht) < 3:
                continue

            today = ht.iloc[-1]
            yesterday = ht.iloc[-2]

            from decision_card_signals import double_green_breakout

            if double_green_breakout(
                float(yesterday.get("profit_pct") or 0),
                str(yesterday.get("預警") or ""),
                float(today.get("profit_pct") or 0),
                str(today.get("預警") or ""),
            ):
                screened.append({
                    "stock_id": sid, "stock_name": sname,
                    "close": today["close"], "profit": today["獲利"],
                    "temp": today["溫度計"], "bias": today["月乖離"],
                    "space_60": card["space_60"]
                })
        return screened


class ChartGenerator:
    """假隨機 K 線已停用。導航圖請用 generate_chart（真實 OHLC）。"""

    @staticmethod
    def draw_180d_chart(*args, **kwargs):
        raise RuntimeError(
            "ChartGenerator.draw_180d_chart 已停用（會畫假資料）。請用 generate_chart。"
        )


def html_escape(val) -> str:
    return (
        str(val if val is not None else "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def format_nav_volume_label(volume_lots) -> str:
    """導航圖量標：庫內是張（興櫃可小數）。缺官方量標缺，不准假 0。

    薄量日（<1 張）改標股數，避免 round 成「量 0張」看起來像沒成交。
    """
    if volume_lots is None:
        return "量 缺"
    try:
        v = float(volume_lots)
    except (TypeError, ValueError):
        return "量 缺"
    if v != v:  # NaN
        return "量 缺"
    if v < 0:
        v = 0.0
    if v == 0:
        return "量 0張"
    if v < 1:
        shares = int(round(v * 1000.0))
        if shares <= 0:
            shares = 1
        return f"量 {shares:,}股"
    n = int(round(v))
    return f"量 {n:,}張"


def align_ohlc_to_tw_open_days(
    df: pd.DataFrame,
    *,
    skip_invent_dates: Optional[set] = None,
) -> pd.DataFrame:
    """開市日軸連續：有官方列用真開高低收量；缺列＝前收停價＋量 0＋is_halt。

    週末／國定假不進軸。不准編高低振幅、不准填假量柱。只做圖上展示對齊，不寫庫。
    skip_invent_dates：官方月表已確認當日無列（休市／該檔未交易）→ 不准發明停價柱。
    """
    if df is None or getattr(df, "empty", True):
        return df
    work = df.copy()
    work["date"] = work["date"].astype(str).str.replace("-", "", regex=False).str[:8]
    for col in ("open", "high", "low", "close", "volume"):
        if col not in work.columns:
            return df
        work[col] = pd.to_numeric(work[col], errors="coerce")
    work = work.dropna(subset=["date", "close"]).reset_index(drop=True)
    if work.empty:
        return work
    work = work.sort_values("date", kind="mergesort").drop_duplicates("date", keep="last")
    work = work.reset_index(drop=True)
    from trading_calendar import iter_tw_open_days

    days = iter_tw_open_days(str(work["date"].iloc[0]), str(work["date"].iloc[-1]))
    if not days:
        return work
    skip_invent = {
        str(x).replace("-", "")[:8]
        for x in (skip_invent_dates or set())
        if str(x).replace("-", "")[:8]
    }
    # 用 dict of tuples／tolist，不准 iterrows（壓撐名單會對齊上千檔）
    dates = [str(x) for x in work["date"].tolist()]
    opens = pd.to_numeric(work["open"], errors="coerce").tolist()
    highs = pd.to_numeric(work["high"], errors="coerce").tolist()
    lows = pd.to_numeric(work["low"], errors="coerce").tolist()
    closes = pd.to_numeric(work["close"], errors="coerce").tolist()
    vols = pd.to_numeric(work["volume"], errors="coerce").tolist()
    by_d = {
        d: (opens[i], highs[i], lows[i], closes[i], vols[i])
        for i, d in enumerate(dates)
    }
    name = ""
    if "stock_name" in work.columns:
        try:
            name = str(work["stock_name"].dropna().iloc[-1] or "")
        except Exception:
            name = ""
    sid = ""
    if "stock_id" in work.columns:
        try:
            sid = str(work["stock_id"].dropna().iloc[-1] or "")
        except Exception:
            sid = ""
    src = ""
    if "quote_source" in work.columns:
        try:
            src = str(work["quote_source"].dropna().iloc[-1] or "")
        except Exception:
            src = ""
    rows = []
    prev_close = None
    n_fill = 0
    for d in days:
        raw = by_d.get(d)
        if raw is not None:
            try:
                o = float(raw[0]) if raw[0] == raw[0] else 0.0
                h = float(raw[1]) if raw[1] == raw[1] else 0.0
                l = float(raw[2]) if raw[2] == raw[2] else 0.0
                c = float(raw[3]) if raw[3] == raw[3] else 0.0
                v = float(raw[4]) if raw[4] == raw[4] else 0.0
            except (TypeError, ValueError):
                o = h = l = c = 0.0
                v = 0.0
            if c <= 0 and prev_close and prev_close > 0:
                o = h = l = c = float(prev_close)
                v = 0.0
                halt = True
                n_fill += 1
            else:
                if h <= 0:
                    h = max(o, c, l) if max(o, c, l) > 0 else c
                if l <= 0:
                    l = min(x for x in (o, c, h) if x > 0) if h > 0 else c
                # 真無成交或官方停價：無量且高低同價 → halt；有量不准當假停
                halt = bool(v <= 0 and abs(h - l) <= 1e-8)
                if c > 0:
                    prev_close = c
            row = {
                "date": d,
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": max(0.0, v),
                "is_halt": halt,
                "no_trade_fill": False,
            }
        elif d in skip_invent:
            # 官方月表已確認無此日：週末／颱風休市／該檔未交易 → 不進軸、不准發明量
            continue
        elif prev_close and prev_close > 0:
            # 開市日庫無列且尚未官方確認：展示停在前一日真收，量 0（僅對齊；應先 ensure 補洞）
            px = float(prev_close)
            row = {
                "date": d,
                "open": px,
                "high": px,
                "low": px,
                "close": px,
                "volume": 0.0,
                "is_halt": True,
                "no_trade_fill": True,
            }
            n_fill += 1
        else:
            continue
        if name:
            row["stock_name"] = name
        if sid:
            row["stock_id"] = sid
        if src:
            row["quote_source"] = src
        rows.append(row)
    if not rows:
        return work
    out = pd.DataFrame(rows)
    out.attrs["no_trade_fill_n"] = int(n_fill)
    out.attrs["no_trade_n"] = int(out["is_halt"].fillna(False).astype(bool).sum())
    return out


# 開市日對齊結果短快取：導航／大量區／多檔名單共用，不准每檔重算假日軸
_ALIGN_OHLC_TTL_SEC = 45.0
_ALIGN_OHLC_LOCK = Lock()
_ALIGN_OHLC_CACHE: dict = {}
_ALIGN_OHLC_CACHE_MAX = 96


def clear_align_ohlc_cache() -> None:
    with _ALIGN_OHLC_LOCK:
        _ALIGN_OHLC_CACHE.clear()


def _align_cache_key(work: pd.DataFrame, sid: str = "") -> tuple:
    if work is None or getattr(work, "empty", True):
        return ("", "", 0, "", "")
    d0 = str(work["date"].iloc[0]) if "date" in work.columns else ""
    d1 = str(work["date"].iloc[-1]) if "date" in work.columns else ""
    # 指紋含整段高低收，避免同長度／同尾價但中間柱被改過還命中
    try:
        import hashlib

        blob = b"".join(
            pd.to_numeric(work[c], errors="coerce")
            .fillna(0.0)
            .to_numpy(dtype=float)
            .tobytes()
            for c in ("open", "high", "low", "close", "volume")
            if c in work.columns
        )
        digest = hashlib.blake2b(blob, digest_size=8).hexdigest()
    except Exception:
        digest = str(len(work))
    return (str(sid or ""), str(d0)[:8], str(d1)[:8], int(len(work)), digest)


def align_ohlc_cached(
    work: pd.DataFrame,
    sid: str = "",
    *,
    skip_invent_dates: Optional[set] = None,
) -> pd.DataFrame:
    """align_ohlc_to_tw_open_days ＋短快取。回傳副本，呼叫端可改。"""
    if work is None or getattr(work, "empty", True):
        return work
    skip_key = tuple(
        sorted(
            str(x).replace("-", "")[:8]
            for x in (skip_invent_dates or set())
            if str(x).replace("-", "")[:8]
        )
    )
    key = _align_cache_key(work, sid) + (skip_key,)
    now = time.monotonic()
    with _ALIGN_OHLC_LOCK:
        hit = _ALIGN_OHLC_CACHE.get(key)
        if hit is not None:
            ts, cached = hit
            if now - float(ts) <= _ALIGN_OHLC_TTL_SEC and cached is not None:
                return cached.copy(deep=True)
    aligned = align_ohlc_to_tw_open_days(work, skip_invent_dates=skip_invent_dates)
    if aligned is None or getattr(aligned, "empty", True):
        return aligned
    with _ALIGN_OHLC_LOCK:
        if len(_ALIGN_OHLC_CACHE) >= _ALIGN_OHLC_CACHE_MAX:
            oldest = sorted(_ALIGN_OHLC_CACHE.items(), key=lambda kv: kv[1][0])[
                : _ALIGN_OHLC_CACHE_MAX // 2
            ]
            for k, _ in oldest:
                _ALIGN_OHLC_CACHE.pop(k, None)
        _ALIGN_OHLC_CACHE[key] = (time.monotonic(), aligned.copy(deep=True))
    return aligned.copy(deep=True)


def nav_volume_bar_heights(volumes) -> tuple:
    """視窗內量柱資料層＝官方成交量（張）。

    - 最高正量＝ylim = vmax（軸滿高座標）
    - 其餘正量＝真實張數；真 0／缺欄＝0，不准抬假量
    - 畫圖層開方見 lookup_vol_to_display；這裡不准改真數
    """
    raw = pd.to_numeric(pd.Series(volumes), errors="coerce")
    missing = raw.isna().to_numpy(dtype=bool)
    vals = raw.fillna(0.0).to_numpy(dtype=float)
    vals = np.where(vals < 0, 0.0, vals)
    pos_mask = (vals > 0) & (~missing)
    pos = vals[pos_mask]
    if pos.size == 0:
        return np.zeros_like(vals), 1.0, missing
    vmax = float(pos.max())
    if vmax <= 0:
        return np.zeros_like(vals), 1.0, missing
    heights = np.zeros_like(vals)
    heights[pos_mask] = vals[pos_mask]
    return heights, vmax, missing


def volume_bar_display_heights(volumes) -> tuple:
    """導航／大量區共用入口（別名）。"""
    return nav_volume_bar_heights(volumes)


# 查股凡有日 K／量柱（結構／大量撐壓／高低導航）：同一套紅綠、柱寬、線寬質感。
LOOKUP_CANDLE_UP = "#e53935"
LOOKUP_CANDLE_DN = "#00897b"
LOOKUP_CANDLE_HALT = "#9e9e9e"
LOOKUP_QUOTE_FLAT = "#0B0B0B"  # 平盤字色（漲紅跌綠平黑；與 K 柱平盤當紅分開）
LOOKUP_CANDLE_BODY_W = 0.70
LOOKUP_CANDLE_WICK_LW = 1.40
LOOKUP_CANDLE_BODY_LW = 0.40
LOOKUP_VOL_BAR_W = 0.84
LOOKUP_SPIKE_VOL = "#f9a825"
# 無成交／停價量柱貼底佔槽（相對視窗 max 顯示高）。Rectangle 強制畫，JPEG 不准吃成挖洞。
LOOKUP_VOL_FLOOR_FRAC = 0.015
LOOKUP_VOL_FLOOR_FACE = "#546e7a"
LOOKUP_VOL_FLOOR_EDGE = "#37474f"
# 正量最低可視；必須高於灰短柱；不准齊頭夾成平線。
LOOKUP_VOL_MIN_VISIBLE_FRAC = 0.035
# 柱高開方：起伏可讀；軸標另用稀疏真張數刻度（不准每 1k 全列擠標）。
LOOKUP_VOL_DISPLAY_POWER = 0.5
LOOKUP_VOL_AXIS_MIN_GAP_FRAC = 0.15
LOOKUP_VOL_AXIS_MAX_TICKS = 6


def lookup_vol_to_display(volumes, vmax: float, *, power: float | None = None, **_ignore) -> np.ndarray:
    """畫圖層柱高：h = (v/vmax)^p * vmax；最高正量仍＝vmax。真 0／負＝0。"""
    p = float(LOOKUP_VOL_DISPLAY_POWER if power is None else power)
    vmax = max(float(vmax), 1e-9)
    raw = pd.to_numeric(pd.Series(volumes), errors="coerce").fillna(0.0).to_numpy(dtype=float)
    out = np.zeros_like(raw, dtype=float)
    pos = raw > 0
    if pos.any():
        ratio = np.clip(raw[pos] / vmax, 0.0, None)
        out[pos] = np.power(ratio, p) * vmax
    return out


def lookup_vol_from_display(height: float, vmax: float, *, power: float | None = None, **_ignore) -> float:
    """軸顯示座標 → 真實張數（開方反變換；僅給非刻度位置估用）。"""
    p = float(LOOKUP_VOL_DISPLAY_POWER if power is None else power)
    vmax = max(float(vmax), 1e-9)
    h = float(height)
    if h <= 0:
        return 0.0
    return float((h / vmax) ** (1.0 / p) * vmax)


def lookup_vol_axis_true_ticks(vmax: float) -> list[float]:
    """依窗內最大量選稀疏真張數刻度（約 3～6 個），標籤不互壓。

    量大優先：1k／3k／5k／7k／9k 或 2k／4k／6k／8k／1萬（不准 0／1k／2k／3k／4k 每千一檔）。
    量小：100／300／500 或 100／200／300。
    """
    vmax = max(float(vmax), 1e-9)

    def _clip_seq(vals: list[float]) -> list[float]:
        out = [0.0]
        for v in vals:
            fv = float(v)
            if fv <= 0 or fv > vmax * 1.001:
                continue
            if abs(fv - out[-1]) < 1e-9:
                continue
            out.append(fv)
        return out

    # 候選順序＝偏好：奇千／偶千先於密級距
    sequences: list[tuple[int, list[float]]] = []  # (preference, seq)
    if vmax >= 4000:
        sequences.append((3, _clip_seq([1000, 3000, 5000, 7000, 9000, 11000, 13000, 15000])))
        sequences.append((3, _clip_seq([2000, 4000, 6000, 8000, 10000, 12000, 14000, 16000, 20000])))
        sequences.append((2, _clip_seq([3000, 6000, 9000, 12000, 15000])))
        sequences.append((2, _clip_seq([5000, 10000, 15000, 20000])))
    if vmax >= 1500:
        sequences.append((2, _clip_seq([1000, 3000, 5000, 7000])))
        sequences.append((2, _clip_seq([2000, 4000, 6000, 8000])))
        # 故意不放 step=1000 的 0/1/2/3/4k 密列
    if vmax >= 400:
        sequences.append((2, _clip_seq([100, 300, 500, 700, 900, 1100, 1300])))
        sequences.append((2, _clip_seq([200, 400, 600, 800, 1000])))
        sequences.append((1, _clip_seq([100, 200, 300, 400, 500])))
    if vmax >= 80:
        sequences.append((1, _clip_seq([50, 150, 250, 350, 450])))
        sequences.append((1, _clip_seq([100, 200, 300])))
        sequences.append((0, _clip_seq([20, 40, 60, 80])))
    sequences.append((0, _clip_seq([10, 30, 50, 70])))
    sequences.append((0, [0.0, float(vmax)]))

    def _thin(true_vals: list[float], *, min_gap_frac: float) -> list[float]:
        kept: list[float] = []
        min_gap = float(vmax) * float(min_gap_frac)
        for v in true_vals:
            d = float(lookup_vol_to_display([v], vmax)[0])
            if not kept:
                kept.append(float(v))
                continue
            d_prev = float(lookup_vol_to_display([kept[-1]], vmax)[0])
            if d - d_prev >= min_gap - 1e-9:
                kept.append(float(v))
        top_need = float(vmax) * float(LOOKUP_VOL_AXIS_MIN_GAP_FRAC)
        if kept and abs(kept[-1] - vmax) > 1e-6:
            d_last = float(lookup_vol_to_display([kept[-1]], vmax)[0])
            if (float(vmax) - d_last) >= top_need - 1e-9:
                kept.append(float(vmax))
            else:
                kept[-1] = float(vmax)
        # 掛上 vmax 後整段再以嚴間距清一次（含中段 5k→7k、頂端 7k→窗頂）
        if len(kept) >= 2:
            cleaned = [kept[0]]
            for v in kept[1:]:
                d = float(lookup_vol_to_display([v], vmax)[0])
                d_prev = float(lookup_vol_to_display([cleaned[-1]], vmax)[0])
                if d - d_prev >= top_need - 1e-9:
                    cleaned.append(float(v))
                elif abs(v - vmax) <= 1e-6:
                    cleaned[-1] = float(vmax)
            if abs(cleaned[-1] - vmax) > 1e-6:
                cleaned[-1] = float(vmax)
            kept = cleaned
        max_n = int(LOOKUP_VOL_AXIS_MAX_TICKS)
        if len(kept) <= max_n:
            return kept
        # 必留 0 與 vmax，中間均勻抽樣，不准截掉頂端真 max
        mid = kept[1:-1]
        need = max_n - 2
        if need <= 0:
            return [kept[0], kept[-1]]
        if len(mid) <= need:
            return kept[:1] + mid + kept[-1:]
        idxs = [int(round(i * (len(mid) - 1) / (need - 1))) for i in range(need)] if need > 1 else [len(mid) // 2]
        picked = []
        for i in idxs:
            if mid[i] not in picked:
                picked.append(mid[i])
        return [kept[0]] + picked + [kept[-1]]

    def _is_dense_thousands(vals: list[float]) -> bool:
        """抓 0/1k/2k/3k/4k 這種每千一檔（不准用）。"""
        mids = [v for v in vals if 0 < v < vmax * 0.98]
        if len(mids) < 3:
            return False
        steps = [mids[i + 1] - mids[i] for i in range(len(mids) - 1)]
        return bool(steps) and max(steps) <= 1000 + 1e-6 and min(steps) >= 1000 - 1e-6

    best: list[float] | None = None
    best_score = (-99, -1, -1, -1, -1.0)
    for pref, seq in sequences:
        for gap_frac in (0.11, 0.13, LOOKUP_VOL_AXIS_MIN_GAP_FRAC):
            thinned = _thin([float(x) for x in seq], min_gap_frac=gap_frac)
            n = len(thinned)
            if n < 2 or _is_dense_thousands(thinned):
                continue
            gaps = [
                float(lookup_vol_to_display([thinned[i]], vmax)[0])
                - float(lookup_vol_to_display([thinned[i - 1]], vmax)[0])
                for i in range(1, len(thinned))
            ]
            min_g = min(gaps) if gaps else 0.0
            # 偏好：奇／偶千序列、4～6 檔、步進≥2k 的中段、顯示不互壓
            mids = [v for v in thinned if 0 < v < vmax * 0.98]
            mid_steps = [mids[i + 1] - mids[i] for i in range(len(mids) - 1)]
            step_ok = 1 if (not mid_steps or min(mid_steps) >= 2000 - 1e-6) else 0
            ideal = 2 if 4 <= n <= 6 else (1 if n == 3 else 0)
            score = (pref, step_ok, ideal, n, min_g / vmax)
            if score > best_score:
                best_score = score
                best = thinned
    return best if best else [0.0, float(vmax)]


def configure_lookup_vol_axis(ax, vmax: float, **_ignore) -> None:
    """量軸稀疏真張數刻度（靈活級距）；柱高開方只影響顯示座標，標籤仍是真量。"""
    import matplotlib.ticker as mticker

    vmax = max(float(vmax), 1e-9)
    ax._wayne_lookup_vol_vmax = vmax  # noqa: SLF001

    def _fmt_true(v: float) -> str:
        if v <= 0:
            return "0"
        if v >= 1000:
            return f"{int(round(v)):,}"
        if v >= 10:
            return f"{int(round(v))}"
        return f"{v:.1f}"

    true_ticks = lookup_vol_axis_true_ticks(vmax)
    disp_ticks = [float(lookup_vol_to_display([v], vmax)[0]) for v in true_ticks]
    ax.set_yticks(disp_ticks)
    label_by_tick = {round(t, 6): _fmt_true(v) for t, v in zip(disp_ticks, true_ticks)}

    def _fmt(h, _pos=None):
        key = round(float(h), 6)
        if key in label_by_tick:
            return label_by_tick[key]
        return _fmt_true(lookup_vol_from_display(h, vmax))

    ax.yaxis.set_major_formatter(mticker.FuncFormatter(_fmt))


def lookup_candle_up_mask(opens, closes, *, halt=None) -> np.ndarray:
    """K／量顯示色：陽紅陰綠＝收 vs 開（對齊籌碼K線；無開才比昨收）。"""
    from decision_card_signals import candle_body_up_taiwan

    opens = np.asarray(opens, dtype=float)
    closes = np.asarray(closes, dtype=float)
    n = int(closes.shape[0])
    if halt is None:
        halt_arr = np.zeros(n, dtype=bool)
    else:
        halt_arr = np.asarray(halt, dtype=bool)
        if halt_arr.shape[0] != n:
            halt_arr = np.zeros(n, dtype=bool)
    up = np.zeros(n, dtype=bool)
    for i in range(n):
        if bool(halt_arr[i]):
            continue
        prev = float(closes[i - 1]) if i and np.isfinite(closes[i - 1]) else None
        up[i] = bool(candle_body_up_taiwan(float(closes[i]), prev, float(opens[i])))
    return up


def paint_lookup_ohlc_candles(
    ax,
    xs,
    opens,
    highs,
    lows,
    closes,
    *,
    halt=None,
    spike_i: int | None = None,
    span: float | None = None,
    z: int = 3,
) -> np.ndarray:
    """結構／大量／導航共用日 K。回傳 up_mask（停牌列 False）。"""
    from matplotlib.collections import LineCollection

    xs = np.asarray(xs, dtype=float)
    opens = np.asarray(opens, dtype=float)
    highs = np.asarray(highs, dtype=float)
    lows = np.asarray(lows, dtype=float)
    closes = np.asarray(closes, dtype=float)
    n = int(closes.shape[0])
    if halt is None:
        halt_arr = np.zeros(n, dtype=bool)
    else:
        halt_arr = np.asarray(halt, dtype=bool)
        if halt_arr.shape[0] != n:
            halt_arr = np.zeros(n, dtype=bool)
    up_mask = lookup_candle_up_mask(opens, closes, halt=halt_arr)
    colors = np.where(up_mask, LOOKUP_CANDLE_UP, LOOKUP_CANDLE_DN)
    trade_i = np.flatnonzero(~halt_arr)
    if span is None or not (span > 0):
        finite = np.isfinite(highs) & np.isfinite(lows)
        if finite.any():
            span = float(np.nanmax(highs[finite]) - np.nanmin(lows[finite]))
        else:
            span = 1.0
        span = max(span, 1e-6)
    if trade_i.size:
        wick_segs = [
            [(float(xs[i]), float(lows[i])), (float(xs[i]), float(highs[i]))]
            for i in trade_i
        ]
        ax.add_collection(
            LineCollection(
                wick_segs,
                colors=[colors[i] for i in trade_i],
                linewidths=LOOKUP_CANDLE_WICK_LW,
                zorder=z,
                capstyle="round",
            )
        )
        body_h = np.maximum(np.abs(closes[trade_i] - opens[trade_i]), span * 0.002)
        body_bot = np.minimum(opens[trade_i], closes[trade_i])
        body_w = np.full(trade_i.size, LOOKUP_CANDLE_BODY_W, dtype=float)
        body_lw = np.full(trade_i.size, LOOKUP_CANDLE_BODY_LW, dtype=float)
        edge = [colors[i] for i in trade_i]
        if spike_i is not None and 0 <= int(spike_i) < n and not bool(halt_arr[int(spike_i)]):
            for j, i in enumerate(trade_i):
                if int(i) == int(spike_i):
                    body_w[j] = LOOKUP_CANDLE_BODY_W + 0.06
                    body_lw[j] = 1.0
                    edge[j] = LOOKUP_SPIKE_VOL
                    break
        ax.bar(
            xs[trade_i],
            body_h,
            bottom=body_bot,
            width=body_w,
            color=[colors[i] for i in trade_i],
            edgecolor=edge,
            linewidth=body_lw,
            zorder=z,
            align="center",
        )
    for i in np.flatnonzero(halt_arr):
        cl = float(closes[i])
        x = float(xs[i])
        ax.plot(
            [x - 0.38, x + 0.38],
            [cl, cl],
            color=LOOKUP_CANDLE_HALT,
            linewidth=1.7,
            zorder=z + 1,
            solid_capstyle="round",
        )
        ax.plot(
            [x, x],
            [cl - span * 0.004, cl + span * 0.004],
            color=LOOKUP_CANDLE_HALT,
            linewidth=1.2,
            zorder=z + 1,
        )
    return up_mask


def paint_lookup_volume_bars(
    ax,
    xs,
    volumes,
    candle_up,
    *,
    halt=None,
    spike_i: int | None = None,
    secondary_i: int | None = None,
    secondary_color: str = "#42a5f5",
    z: int = 3,
) -> tuple:
    """結構／大量／導航共用日量柱。回 (heights, ylim, missing)。

    資料層 heights＝官方真實張數；畫圖層＝開方比例（起伏可讀、尖峰仍最高）。
    軸標＝稀疏真張數刻度（靈活級距，不准 1k 全列擠標）。
    過矮再抬最低可視（仍保留相對起伏）。無成交／停價／缺量＝貼底灰短柱。
    """
    xs = np.asarray(xs, dtype=float)
    up = np.asarray(candle_up, dtype=bool)
    n = int(xs.shape[0])
    if halt is None:
        halt_arr = np.zeros(n, dtype=bool)
    else:
        halt_arr = np.asarray(halt, dtype=bool)
        if halt_arr.shape[0] != n:
            halt_arr = np.zeros(n, dtype=bool)
    heights, ylim, missing = nav_volume_bar_heights(volumes)
    vol_vals = pd.to_numeric(pd.Series(volumes), errors="coerce").fillna(0.0).to_numpy(dtype=float)
    zero_i = np.flatnonzero(halt_arr | (vol_vals <= 0) | missing)
    miss_arr = np.asarray(missing, dtype=bool)
    vol_draw = lookup_vol_to_display(heights, ylim)
    floor_h = max(float(ylim) * float(LOOKUP_VOL_FLOOR_FRAC), 1e-9)
    min_h = max(float(ylim) * float(LOOKUP_VOL_MIN_VISIBLE_FRAC), floor_h * 1.35, 1e-9)
    short_pos = (
        (vol_draw > 0)
        & (vol_draw < min_h)
        & (~halt_arr)
        & (~miss_arr)
    )
    if short_pos.any():
        short_h = vol_draw[short_pos]
        hi = float(np.max(short_h))
        lo = float(np.min(short_h))
        band_lo = max(min_h * 0.55, floor_h * 1.15)
        if band_lo >= min_h:
            band_lo = min_h * 0.85
        if hi <= lo + 1e-12:
            vol_draw[short_pos] = min_h
        else:
            vol_draw[short_pos] = band_lo + (short_h - lo) / (hi - lo) * (min_h - band_lo)
    vol_draw[zero_i] = 0.0
    colors = [
        LOOKUP_CANDLE_HALT if halt_arr[i] else (LOOKUP_CANDLE_UP if up[i] else LOOKUP_CANDLE_DN)
        for i in range(n)
    ]
    ax.bar(xs, vol_draw, color=colors, width=LOOKUP_VOL_BAR_W, zorder=z, linewidth=0)
    if zero_i.size:
        half_w = LOOKUP_VOL_BAR_W * 0.5
        for i in zero_i:
            ax.add_patch(
                patches.Rectangle(
                    (float(xs[i]) - half_w, 0.0),
                    LOOKUP_VOL_BAR_W,
                    floor_h,
                    facecolor=LOOKUP_VOL_FLOOR_FACE,
                    edgecolor=LOOKUP_VOL_FLOOR_EDGE,
                    linewidth=0.9,
                    zorder=z + 3,
                    clip_on=False,
                )
            )
    if spike_i is not None:
        si = int(spike_i)
        if 0 <= si < n and not bool(halt_arr[si]) and float(vol_vals[si]) > 0 and float(heights[si]) > 0:
            spike_h = max(float(vol_draw[si]) if si < len(vol_draw) else 0.0, min_h)
            ax.bar(
                [float(xs[si])],
                [spike_h],
                color=LOOKUP_SPIKE_VOL,
                width=LOOKUP_VOL_BAR_W + 0.08,
                zorder=z + 1,
                linewidth=0,
            )
    # 下一層／次大量參考日另色匡選（與主爆大量日並存）
    if secondary_i is not None:
        mi = int(secondary_i)
        if (
            0 <= mi < n
            and (spike_i is None or int(mi) != int(spike_i))
            and not bool(halt_arr[mi])
            and float(vol_vals[mi]) > 0
            and float(heights[mi]) > 0
        ):
            sec_h = max(float(vol_draw[mi]) if mi < len(vol_draw) else 0.0, min_h)
            ax.bar(
                [float(xs[mi])],
                [sec_h],
                color=str(secondary_color or "#42a5f5"),
                width=LOOKUP_VOL_BAR_W + 0.08,
                zorder=z + 1,
                linewidth=0,
            )
    configure_lookup_vol_axis(ax, ylim)
    return heights, ylim, missing


def _tw_tick(px) -> float:
    """證交所現股升降單位。漲跌停價四捨五入用這一檔。"""
    try:
        p = abs(float(px))
    except (TypeError, ValueError):
        return 0.01
    if p < 10:
        return 0.01
    if p < 50:
        return 0.05
    if p < 100:
        return 0.10
    if p < 500:
        return 0.50
    if p < 1000:
        return 1.0
    return 5.0


def _round_tw_tick(px) -> float:
    try:
        v = float(px)
    except (TypeError, ValueError):
        return 0.0
    tick = _tw_tick(v)
    if tick <= 0:
        return v
    return round(int(v / tick + 0.5) * tick, 6)


def _limit_band_px(prev, band: float):
    try:
        p = float(prev)
    except (TypeError, ValueError):
        return None
    if p <= 0:
        return None
    raw = p * (1.0 + float(band))
    out = _round_tw_tick(raw)
    if band > 0 and out <= p:
        out = _round_tw_tick(p + _tw_tick(p))
    if band < 0 and out >= p:
        t = _tw_tick(p)
        out = _round_tw_tick(p - t) if p > t else out
    return out


def quote_limit_side(close, prev=None, pct=None, *, emerging: bool = False):
    """只認漲停／跌停。普通漲跌回 None，畫面維持原本紅綠字。
    興櫃無漲跌幅限制＝不准當漲停／跌停洗底。"""
    if emerging:
        return None
    try:
        c = float(close)
    except (TypeError, ValueError):
        return None
    if c <= 0:
        return None
    prev_f = None
    try:
        if prev not in (None, "", 0, 0.0):
            prev_f = float(prev)
            if prev_f <= 0:
                prev_f = None
    except (TypeError, ValueError):
        prev_f = None
    pct_f = None
    try:
        if pct not in (None, ""):
            pct_f = float(pct)
    except (TypeError, ValueError):
        pct_f = None
    if pct_f is None and prev_f:
        pct_f = (c - prev_f) / prev_f * 100.0

    def _hit(limit_px, want_up: bool) -> bool:
        if limit_px is None:
            return False
        tick = _tw_tick(limit_px)
        if abs(c - limit_px) <= 1e-6:
            return True
        # 官方％已貼板、價差不超過一檔：安瑞-KY 9.88% 對 8.34 vs 計算 8.35。
        if pct_f is None:
            return False
        if want_up and pct_f >= 9.85 and abs(c - limit_px) <= tick + 1e-9:
            return True
        if (not want_up) and pct_f <= -9.85 and abs(c - limit_px) <= tick + 1e-9:
            return True
        return False

    if prev_f:
        up10, dn10 = _limit_band_px(prev_f, 0.10), _limit_band_px(prev_f, -0.10)
        up20, dn20 = _limit_band_px(prev_f, 0.20), _limit_band_px(prev_f, -0.20)
        if _hit(up10, True) or _hit(up20, True):
            return "up"
        if _hit(dn10, False) or _hit(dn20, False):
            return "down"
    if pct_f is None:
        return None
    a = abs(pct_f)
    if 9.85 <= a <= 10.55 or 19.50 <= a <= 21.0:
        return "up" if pct_f > 0 else "down"
    return None


def _card_is_emerging(card) -> bool:
    """卡片／查股是否興櫃：無漲跌停、營收走櫃買興櫃 OpenAPI。"""
    if not isinstance(card, dict):
        return False
    if str(card.get("quote_source") or "").strip() == "emerging_quotes":
        return True
    if str(card.get("listing") or "").startswith("興櫃"):
        return True
    try:
        from universe import stock_is_emerging

        return bool(
            stock_is_emerging(
                str(card.get("stock_id") or ""),
                quote_source=str(card.get("quote_source") or ""),
            )
        )
    except Exception:
        return False


def quote_limit_chip_colors(side, C=None):
    pal = C or _CARD
    if side == "up":
        return pal.get("limit_up_bg", "#C62828"), pal.get("limit_fg", "#FFFFFF")
    if side == "down":
        return pal.get("limit_down_bg", "#2E7D32"), pal.get("limit_fg", "#FFFFFF")
    return None


def _fmt_price(p) -> str:
    """股價顯示：千元以上不要小數，避免萬元股把獲利欄擠爆。"""
    try:
        v = float(p)
    except (TypeError, ValueError):
        return "—"
    av = abs(v)
    if av >= 1000:
        return f"{v:,.0f}"
    if av >= 100:
        s = f"{v:,.1f}"
        return s[:-2] if s.endswith(".0") else s
    s = f"{v:,.2f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s or "0"


def _fmt_price_signed(p) -> str:
    try:
        v = float(p)
    except (TypeError, ValueError):
        return "—"
    body = _fmt_price(abs(v))
    if v > 0:
        return f"+{body}"
    if v < 0:
        return f"-{body}"
    return body


def _trend_note_short(note: str) -> str:
    """升降註縮短，避免與主標雙 pill 擠成一團。"""
    n = str(note or "").strip()
    return {
        "價未新低": "未新低",
        "價溫背離": "背離",
    }.get(n, n)


def dual_trend_pill_geom(body_h: float) -> dict:
    """升降雙標：格子上下對切各 50%。上半主標、下半註，底色鋪滿各半格。

    單標（只有升溫／最低溫、沒有註）仍走中間一顆 pill，不切兩半。
    """
    h = max(float(body_h), 1.0)
    half = h * 0.5
    return {
        "main_fs": 10.2,
        "note_fs": 10.2,
        "main_h": half,
        "note_h": half,
        "main_dy": h * 0.25,
        "note_dy": h * 0.25,
        "rounding": 0.0,
        "gap": 0.0,
        "edge": 0.0,
    }


def dual_trend_half_boxes(x: float, y1: float, col_w: float, body_h: float) -> dict:
    """格底 y1。回傳上半／下半 (x, y, w, h) 與文字中心。"""
    g = dual_trend_pill_geom(body_h)
    half = float(g["main_h"])
    cx = x + col_w / 2.0
    return {
        "main_box": (x, y1 + half, col_w, half),
        "note_box": (x, y1, col_w, half),
        "main_xy": (cx, y1 + half + half / 2.0),
        "note_xy": (cx, y1 + half / 2.0),
        "main_fs": g["main_fs"],
        "note_fs": g["note_fs"],
    }


def _fmt_md(date_val) -> str:
    d = str(date_val or "")
    if len(d) == 8 and d.isdigit():
        return f"{d[0:4]}/{d[4:6]}/{d[6:8]}"
    return d


def _fp(size, weight="normal"):
    # 可變字型數值軸：內文一律偏粗，避免落到 100 細體。
    if isinstance(weight, str):
        weight = {"light": 500, "normal": 700, "medium": 750, "bold": 800, "heavy": 900}.get(
            weight.lower(), 700
        )
    path = _weight_font_path(weight) if os.path.exists(FONT_PATH) else ""
    kwargs = {"size": size}
    if path:
        # 靜態字重檔已壓好，再傳 numeric weight 會讓 findfont 找不到 normal／bold 而警告。
        kwargs["fname"] = path
    else:
        kwargs["weight"] = weight
    return fm.FontProperties(**kwargs)


def _cell(ax, x, y, w, h, facecolor="#ffffff", edge="#c5c5c5", lw=0.8):
    ax.add_patch(
        patches.FancyBboxPatch(
            (x, y),
            w,
            h,
            boxstyle="square,pad=0",
            facecolor=facecolor,
            edgecolor=edge,
            linewidth=lw,
            linestyle=(0, (1.6, 1.1)),
            mutation_aspect=1,
        )
    )


_WARN_COLORS = {
    "60低": "#1565C0",
    "K20低": "#2E7D32",
    "K20高": "#C62828",
    "最高價": "#C62828",
    "20高": "#C62828",
    "No": "#6B7280",
}


def _fmt_num(v, nd=2) -> str:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return "—"
    if nd == 0:
        return str(int(round(f)))
    return f"{f:,.{nd}f}"


def _fmt_pct(v) -> str:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return "—"
    return f"{f:+.1f}%"


def signed_pct_ink(val) -> str:
    """台股漲紅跌綠。正數紅、負數綠。不是買訊，也不是最高價／最高溫。"""
    C = _CARD
    try:
        v = float(val)
    except (TypeError, ValueError):
        return C["ink"]
    if v > 0:
        return C["up"]
    if v < 0:
        return C["down"]
    return C["down"]


# 深底白字門檻：相對亮度低於此 → 白字（表列有色格）
_WASH_WHITE_INK_LUM = 0.42
# 淺底偏好字色（漲紅／跌綠）對比下限；表列字偏大，4.0 夠讀，保住紅字在淺綠上
_WASH_PREFER_MIN_CONTRAST = 4.0


def cell_ink_on_wash(bg, prefer=None) -> str:
    """淺底深字、深底白字。prefer＝欄位喜好色（漲紅／跌綠／墨）；對比不夠改墨字。"""
    C = _CARD
    bg = bg or C["white"]
    try:
        if _lum(bg) < _WASH_WHITE_INK_LUM:
            return C["white"]
    except Exception:
        pass
    cand = prefer or C["ink"]
    if cand in (C["white"], None, ""):
        cand = C["ink"]
    try:
        if _wcag(cand, bg) >= _WASH_PREFER_MIN_CONTRAST:
            return cand
    except Exception:
        pass
    return C["ink"]


def ink_on_fill(fg, bg) -> str:
    """紅底夠深才改白字，只為對比。淡粉／白／綠底仍用喜好色。"""
    return cell_ink_on_wash(bg, prefer=fg)


def _chg_color(v) -> str:
    return signed_pct_ink(v)


def _temp_num(v):
    if v is None:
        return None
    s = str(v).replace("°C", "").replace("℃", "").replace("C", "").strip()
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def _temp_color(v) -> str:
    t = _temp_num(v)
    if t is None:
        return "#111827"
    if t >= 70:
        return "#C62828"
    if t <= 30:
        return "#1565C0"
    return "#111827"


def _table_records(card: dict) -> list:
    table = card.get("table")
    if table is None:
        return []
    if hasattr(table, "to_dict"):
        return table.to_dict("records")
    return list(table)


def _latest_profit(card: dict):
    rows = _table_records(card)
    if not rows:
        return None
    return rows[0].get("profit_pct")


def _fmt_md_tpl(date_val) -> str:
    d = str(date_val or "")
    if len(d) == 8 and d.isdigit():
        return f"{d[0:4]}/{int(d[4:6])}/{int(d[6:8])}"
    return d


def qty60_lots_from_series(volumes) -> int:
    """季均量（張）。庫內 volume 已是張，只取正量最近 60 根平均，不再除 1000。"""
    vals = []
    seq = [] if volumes is None else list(volumes)
    for v in seq:
        try:
            f = float(v)
        except (TypeError, ValueError):
            continue
        if f > 0:
            vals.append(f)
    tail = vals[-60:]
    if not tail:
        return 0
    return int(round(sum(tail) / len(tail)))


def session_price_label(card) -> str:
    """大字標籤：盤中＝現價；盤後／已收＝已收盤（含 13:30後官方收未進庫）。"""
    return "現價" if bool(card and card.get("is_live")) else "已收盤"


def ohlc_line_bits(card, last=None, prev_c=None) -> list:
    """最上列：今開／今高／今低／昨收。盤中盤後同一套讀法。"""
    src = last if isinstance(last, dict) else {}

    def pick(key):
        v = src.get(key) if src else None
        if v is None and card:
            v = card.get(key)
        return v

    bits = [
        f"今開 {_fmt_price(pick('open'))}",
        f"今高 {_fmt_price(pick('high'))}",
        f"今低 {_fmt_price(pick('low'))}",
    ]
    prev = prev_c
    if prev is None:
        prev = pick("yesterday_close")
        if prev is None:
            prev = pick("prev_close")
    try:
        prev_f = float(prev or 0)
    except (TypeError, ValueError):
        prev_f = 0.0
    if prev_f:
        bits.append(f"昨收 {_fmt_price(prev_f)}")
    return bits


def ohlc_face_rows(card, last=None, prev_c=None) -> list:
    """今開高一列、今低／昨收一列，不要一條長字把昨天跟今天黏在一起。"""
    bits = ohlc_line_bits(card, last, prev_c)
    if len(bits) >= 4:
        return ["　".join(bits[:2]), "　".join(bits[2:4])]
    return ["　".join(bits)] if bits else []


def etf_nav_is_yesterday(card) -> bool:
    """證交所單位淨值是已結算的前一日；盤中對的一定是昨淨值。"""
    if not card:
        return False
    if card.get("is_live"):
        return True
    date = str(card.get("etf_nav_date") or "")
    latest = str(card.get("latest_date") or "")
    return bool(date and latest and date != latest)


def etf_nav_line_bits(card) -> list:
    """左欄第二層：昨淨值一列、折價或溢價一列。折溢價對照昨淨值，不要跟現價黏同一行。"""
    if not card or card.get("etf_nav") is None:
        return []
    try:
        nav_f = float(card.get("etf_nav"))
    except (TypeError, ValueError):
        return []
    if nav_f <= 0:
        return []
    date = str(card.get("etf_nav_date") or "")
    md = f"{date[4:6]}月{date[6:8]}日" if len(date) == 8 else ""
    prev = etf_nav_is_yesterday(card)
    lab = "昨淨值" if prev else "淨值"
    bits = [f"{lab} {nav_f:.2f}" + (f"（{md}）" if md else "")]
    prem = card.get("etf_premium")
    if prem is None:
        return bits
    try:
        pv = float(prem)
    except (TypeError, ValueError):
        return bits
    vs = "（對照昨淨值）" if prev else "（對照淨值）"
    head = "今天" if prev else ""
    if pv > 0.005:
        bits.append(f"{head}溢價 {pv:.2f}%{vs}")
    elif pv < -0.005:
        bits.append(f"{head}折價 {abs(pv):.2f}%{vs}")
    else:
        bits.append(f"{head}平價 {vs}".replace("  ", " "))
    return bits


def _ohlc_nav_extra_h(card, last=None, prev_c=None) -> float:
    """左欄多出來的今低／昨收列＋淨值列＋折溢價列。右欄不再為淨值加高。"""
    extra = 0.0
    if len(ohlc_face_rows(card, last, prev_c)) >= 2:
        extra += _OHLC_STACK
    n = len(etf_nav_line_bits(card))
    if n:
        extra += _NAV_STACK * n
    return extra


def table_row_is_live(card, row_date) -> bool:
    """20 天表第一列若是盤中即時列，日期旁要標盤中。"""
    if not card or not card.get("is_live"):
        return False
    return str(row_date or "") == str(card.get("latest_date") or "")


def _lum(color) -> float:
    """相對亮度（WCAG）；用來判斷字色算亮還是暗。"""
    out = 0.0
    for c, k in zip(mcolors.to_rgb(color), (0.2126, 0.7152, 0.0722)):
        out += k * (c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
    return out


def _mix(color, other, t: float) -> str:
    """把 color 往 other 混 t 比例，用來取深一階的底色或描邊色。"""
    a, b = mcolors.to_rgb(color), mcolors.to_rgb(other)
    return mcolors.to_hex(tuple(x + (y - x) * t for x, y in zip(a, b)))


def _heat_pair(value, stops):
    """依數值在色票停點之間內插底色；字色用深底白／淺底深，不混出髒灰字。"""
    try:
        v = float(value)
    except (TypeError, ValueError):
        bg, fg = stops[0][1], stops[0][2]
        return bg, cell_ink_on_wash(bg, fg)
    if v <= stops[0][0]:
        bg, fg = stops[0][1], stops[0][2]
        return bg, cell_ink_on_wash(bg, fg)
    for i in range(1, len(stops)):
        x0, bg0, fg0 = stops[i - 1]
        x1, bg1, fg1 = stops[i]
        if v <= x1:
            t = 0.0 if x1 == x0 else (v - x0) / (x1 - x0)
            bg = _mix(bg0, bg1, t)
            prefer = fg1 if t >= 0.5 else fg0
            return bg, cell_ink_on_wash(bg, prefer)
    bg, fg = stops[-1][1], stops[-1][2]
    return bg, cell_ink_on_wash(bg, fg)


def is_blank_card_signal(text) -> bool:
    """作者卡 No／空格：灰字、不畫 pill、不洗底。"""
    return str(text or "").strip() in {"", "—", "-", "No", "no"}


def _temp_heat_draw(temp_n, base: str):
    """繪製用連續溫度熱圖：綠段淺綠→深綠，再轉粉紅→深紅（內插）。"""
    C = _CARD
    base = base or C["white"]
    try:
        t = float(temp_n)
    except (TypeError, ValueError):
        return base, C["neutral_fg"]
    if t < 0:
        return base, C["neutral_fg"]
    return _heat_pair(
        t,
        (
            (0.0, "#E8F5E9", C["lo_ink"]),
            (18.0, "#C8E6C9", C["lo_ink"]),
            (36.0, "#A5D6A7", C["lo_ink"]),
            (48.0, "#81C784", C["lo_ink"]),
            (58.0, "#FFF0F5", C["temp_warm_fg"]),
            (66.0, "#F8BBD0", C["temp_hot_fg"]),
            (74.0, "#F48FB1", C["white"]),
            (82.0, "#EC407A", C["white"]),
            (92.0, C["pill_hi"], C["white"]),
            (100.0, "#880E4F", C["white"]),
        ),
    )


def _profit_heat_draw(profit, prev_profit, base: str):
    """獲利格繪製色：數字仍走 cal60；色帶連續讓同一欄讀起來比較順。

    0.0% 貼零綠、0.x% 剛離零實綠；1%～未滿 8% 極淡粉漸層（不再整段死白）；
    ≥8% 粉紅→深紅連續熱圖。不准為好看改％。
    """
    C = _CARD
    bg, fg = profit_cell_style(profit, prev_profit, base)
    try:
        p = float(profit)
    except (TypeError, ValueError):
        return bg, cell_ink_on_wash(bg, fg)
    # 0.0% 貼零、0.x% 脫離零：整格綠底，字色走對比規則。
    if bg in (C["lo_fill"], C["lo_hit_fill"], C["pill_lo"]) or p <= 0.05:
        return bg, cell_ink_on_wash(bg, fg)
    # 1%～未滿 8%：極淡粉連續（對齊作者卡「有漲幅就看得出深淺」），仍紅字。
    if p < 8:
        heat_bg, heat_fg = _heat_pair(
            p,
            (
                (1.0, "#FFF8F9", C["up"]),
                (3.0, "#FFF0F3", C["up"]),
                (5.5, "#FFE4EC", C["up"]),
                (7.9, "#FFEBEE", C["up"]),
            ),
        )
        return heat_bg, heat_fg
    # 高檔連續粉紅→深紅（63% vs 115% 不能同一死色）。
    heat_bg, heat_fg = _heat_pair(
        p,
        (
            (8.0, "#FFEBEE", C["up"]),
            (16.0, "#FFCDD2", C["up"]),
            (28.0, "#F8BBD0", C["up"]),
            (42.0, "#F48FB1", C["up"]),
            (58.0, "#EC407A", C["white"]),
            (78.0, "#D81B60", C["white"]),
            (100.0, C["pill_hi"], C["white"]),
            (130.0, "#880E4F", C["white"]),
        ),
    )
    return heat_bg, heat_fg


def _vol_heat_draw(rank, base: str):
    """120日量前10名：第1最深紅、第10淺紅粉（連續）；以外白底。"""
    C = _CARD
    base = base or C["white"]
    try:
        r = int(rank)
    except (TypeError, ValueError):
        return base, C["neutral_fg"]
    if r > 10 or r < 1:
        return base, C["neutral_fg"]
    # 用「熱度」= 11-rank，讓第1名落在最深停點
    heat = 11 - max(1, min(r, 10))
    return _heat_pair(
        heat,
        (
            (1.0, "#FCE4EC", C["vol_hi_fg"]),
            (4.0, "#F8BBD0", C["vol_hi_fg"]),
            (7.0, "#F48FB1", C["white"]),
            (10.0, C["pill_hi"], C["white"]),
        ),
    )


def _price_badge_row_y(pane_y, row_i, badge_h, badge_gap) -> float:
    """第 0 排對齊原本漲跌那層；多出來的框往上疊，不把收盤價搬走。"""
    return float(pane_y) + 1.35 + int(row_i) * (badge_h + badge_gap)


def _etf_nav_extra_h(card) -> float:
    """舊名：淨值改畫左欄，高度跟 _ohlc_nav_extra_h 同一套。"""
    return _ohlc_nav_extra_h(card)


def attach_etf_price_nav(card: dict, db_path: str = None) -> dict:
    """查股卡收盤旁：官方淨值／折溢價。沒有真數不加欄。"""
    if not card or card.get("error"):
        return card
    try:
        from universe import is_etf_asset

        is_etf = bool(card.get("etf_kind")) or is_etf_asset(
            card.get("asset_type"), str(card.get("stock_id") or "")
        )
    except Exception:
        is_etf = bool(card.get("etf_kind"))
    if not is_etf:
        return card
    if card.get("etf_nav") is not None:
        return card
    try:
        from official_snapshots import etf_price_nav

        info = etf_price_nav(
            str(card.get("stock_id") or ""),
            db_path or get_db_path(),
            close=card.get("close"),
            as_of=str(card.get("latest_date") or card.get("db_as_of") or ""),
        )
    except Exception:
        return card
    if not info:
        return card
    card["etf_nav"] = info.get("nav")
    card["etf_nav_date"] = info.get("date") or ""
    if info.get("premium") is not None:
        card["etf_premium"] = info["premium"]
    return card


def _close_chg_color(chg, C):
    try:
        v = float(chg or 0)
    except (TypeError, ValueError):
        v = 0.0
    if v > 0:
        return C["up"]
    if v < 0:
        return C["down"]
    return C["ink"]


def quote_move_ink(
    change=None,
    *,
    close=None,
    prev=None,
    pct=None,
    up: str = LOOKUP_CANDLE_UP,
    down: str = LOOKUP_CANDLE_DN,
    flat: str = LOOKUP_QUOTE_FLAT,
) -> str:
    """查股四張共用：漲紅、跌綠、平黑。優先 change，否則 close−prev，再 pct。

    官方收顯示走 ``_fmt_price``（不准現股跳動改寫 ETF 真收）。
    K 柱平盤仍可當紅；這裡只定「股價數字／漲跌字」色。漲停／跌停另走 chip。
    """
    v = None
    try:
        if change is not None:
            v = float(change)
    except (TypeError, ValueError):
        v = None
    if v is None:
        try:
            c = float(close)
            p = float(prev)
            if p == p and p > 0 and c == c:
                v = c - p
        except (TypeError, ValueError):
            v = None
    if v is None:
        try:
            if pct is not None:
                v = float(pct)
        except (TypeError, ValueError):
            v = None
    if v is None:
        return flat
    if abs(v) < 1e-9:
        return flat
    return up if v > 0 else down


def _close_move_bits(chg, chg_amt) -> list:
    from tg_layout import format_move_plain

    return [format_move_plain(chg_amt, chg)]


def _card_quote_limit_side(card, last=None, close=None, chg=None, prev=None):
    src = last if isinstance(last, dict) else {}
    c = close
    if c is None:
        c = src.get("close") if src else None
    if c is None and card:
        c = card.get("close")
    p = prev
    if p is None:
        p = src.get("yesterday_close") if src else None
    if p is None and card:
        p = card.get("prev_close")
    pct = chg
    if pct is None and card:
        pct = card.get("change_pct")
    if pct is None and src:
        pct = src.get("pct_change") or src.get("change_pct")
    return quote_limit_side(c, p, pct, emerging=_card_is_emerging(card))


def _paint_limit_square_right(ax, x_right, y_mid, text, fs, bg, fg, tw, *, pad_x=0.55):
    """看盤軟體漲停／跌停：直角方底白字。"""
    s = str(text or "")
    if not s:
        return
    tws = tw(s, fs)
    h = max(3.4, fs * 0.24)
    ax.add_patch(
        patches.Rectangle(
            (x_right - tws - pad_x, y_mid - h / 2),
            tws + pad_x * 2,
            h,
            facecolor=bg,
            edgecolor=bg,
            linewidth=0,
            zorder=2,
        )
    )
    ax.text(
        x_right, y_mid, s, fontproperties=_fp(fs, "bold"),
        color=fg, ha="right", va="center", zorder=3,
    )


def _paint_limit_square_center(ax, cx, cy, text, fs, bg, fg, tw, *, pad_x=0.42, h=2.55):
    s = str(text or "")
    if not s:
        return
    tws = tw(s, fs) if callable(tw) else _text_w(s, fs, CARD_FIG_W, 900)
    box_w = tws + pad_x * 2
    ax.add_patch(
        patches.Rectangle(
            (cx - box_w / 2, cy - h / 2),
            box_w,
            h,
            facecolor=bg,
            edgecolor=bg,
            linewidth=0,
            zorder=3,
        )
    )
    ax.text(
        cx, cy, s, fontproperties=_fp(fs, "bold"),
        color=fg, ha="center", va="center", zorder=4,
    )


def _paint_close_right(ax, tw, C, px_right, y, price_h, close_s, chg_c, chg_bits, card, last=None):
    """右欄現價或收盤／較昨日漲跌。今日小 K 畫在標籤左邊。淨值改畫左欄。"""
    close_y = y + price_h * 0.70
    chg_y = y + price_h * 0.24
    chg_fs = 15.5
    chip = quote_limit_chip_colors(_card_quote_limit_side(card, last), C)
    if chip:
        bg, fg = chip
        _paint_limit_square_right(ax, px_right, close_y, close_s, 28, bg, fg, tw)
    else:
        ax.text(px_right, close_y, close_s, fontproperties=_fp(28, "bold"),
                color=chg_c, ha="right", va="center", zorder=3)
    label = session_price_label(card)
    label_x = px_right - tw(close_s, 28) - (2.7 if chip else 2.0)
    ax.text(label_x, close_y, label,
            fontproperties=_fp(11.0), color=C["ink_soft"], ha="right", va="center", zorder=3)
    ohlc = _card_ohlc_tuple(card, last)
    if ohlc:
        o, hi, lo, cl, prev = ohlc
        # 跟 28pt 現價／收盤同高，畫在白色欄標籤左手邊；不要放標題列。
        cw, ch = 3.2, 5.6
        candle_right = label_x - tw(label, 11.0) - 1.15
        _draw_mini_candle(
            ax, candle_right - cw, close_y - ch * 0.5, cw, ch, o, hi, lo, cl, prev
        )
        ax.text(
            candle_right - cw - 0.35,
            close_y,
            "今K",
            fontproperties=_fp(8.5, "bold"),
            color=C["ink_soft"],
            ha="right",
            va="center",
            zorder=3,
        )
    move_body = "　".join(chg_bits)
    move_prefix = ""
    if ohlc and ohlc[4]:
        move_prefix = "較昨日　"
        if tw(move_prefix + move_body, 15.5) > 36.0:
            chg_fs = 13.5
    # 漲跌金額／幅度不加方底，方底只套當下股價。
    ax.text(px_right, chg_y, move_prefix + move_body,
            fontproperties=_fp(chg_fs, "bold"), color=chg_c, ha="right", va="center", zorder=3)


def _paint_price_left(ax, tw, C, x, y, price_h, card, last, prev_c, mc_val):
    """左欄：今開高、今低／昨收、昨淨值、折溢價、主力成本。折價在淨值下一列。溢紅折綠。"""
    del tw
    cy = y + price_h - _OHLC_STACK
    for line in ohlc_face_rows(card, last, prev_c):
        ax.text(x, cy, line, fontproperties=_fp(13.0), color=C["ink_soft"], va="center", zorder=3)
        cy -= _OHLC_STACK
    for bit in etf_nav_line_bits(card):
        if "溢價" in bit:
            pc = C["up"]
        elif "折價" in bit:
            pc = C["down"]
        else:
            pc = C["ink"]
        ax.text(x, cy, bit, fontproperties=_fp(12.0, "bold"), color=pc, va="center", zorder=3)
        cy -= _NAV_STACK
    if mc_val is not None:
        ax.text(
            x, cy, f"主力成本 {float(mc_val):.2f}（分點平均買超）",
            fontproperties=_fp(12.5, "bold"), color=C["ink"], va="center", zorder=3,
        )


def _pack_badge_rows(pairs, limit: float = 50.0, gap: float = 1.7):
    """徽章左欄換行。4 顆排上二下二；多出來的排在畫面上在上面。"""
    items = [(str(b), float(w)) for b, w in (pairs or [])]
    if not items:
        return []

    def row_w(row):
        if not row:
            return 0.0
        return sum(w for _b, w in row) + gap * (len(row) - 1)

    def fits(row):
        return row_w(row) <= limit + 1e-6

    n = len(items)
    if n == 4:
        top, bot = items[:2], items[2:]
        if fits(top) and fits(bot):
            return [bot, top]
    if n == 5:
        for top_n in (3, 2):
            top, bot = items[:top_n], items[top_n:]
            if fits(top) and fits(bot):
                return [bot, top]

    rows, row, acc = [], [], 0.0
    for b, w in items:
        if row and acc + gap + w > limit:
            rows.append(row)
            row, acc = [], 0.0
        row.append((b, w))
        acc += (gap if acc else 0.0) + w
    if row:
        rows.append(row)
    return rows


def _soft_capsule(wash) -> tuple:
    """高飽和實心方塊改成暗底亮字。回傳 (底色, 字色)。"""
    raw = str(wash or "").strip()
    hx = raw.lstrip("#")
    if len(hx) < 6:
        return "#1E293B", "#F8FAFC"
    try:
        r = int(hx[0:2], 16)
        g = int(hx[2:4], 16)
        b = int(hx[4:6], 16)
    except ValueError:
        return "#1E293B", "#F8FAFC"
    if g >= r + 12 and g >= b:
        return "#063E34", "#4ADE80"
    if r >= g + 8 and r >= 140:
        return "#3F1D2E", "#FF7A85"
    if r > 170 and g > 140:
        return "#3F3208", "#FBBF24"
    return "#1E293B", "#F8FAFC"


def _cell_wash(ax, x, y, w, h, color, edge):
    """整格同一底色。不要上淺下深兩截，溫度計／獲利／量看起來會像破圖。"""
    C = _CARD
    c = color or C["white"]
    if c in (C["white"], C["panel"], C["neutral_bg"]):
        c = C["white"]
    ax.add_patch(patches.Rectangle((x, y), w, h, facecolor=c,
                                   edgecolor=edge, lw=0.5, zorder=2))


def _fg_on_panel(fg, bg=None, panel="#FFFFFF") -> str:
    """介紹圖只有字沒有格底：白字會消失，改用夠對比的深色。"""
    try:
        if fg and _wcag(fg, panel) >= 4.5:
            return fg
    except Exception:
        pass
    for cand in (bg, _CARD.get("hi_ink"), _CARD.get("ink"), "#111827"):
        if not cand:
            continue
        try:
            if _wcag(cand, panel) >= 4.5:
                return cand
        except Exception:
            continue
    return "#111827"


def _wcag(fg, bg) -> float:
    """字色與底色的對比倍數；白字壓深底至少要 4.5 才不吃力。"""
    a, b = sorted((_lum(fg), _lum(bg)), reverse=True)
    return (a + 0.05) / (b + 0.05)


def _draw_trend_half(ax, box, xy, text, bg, fg, fs):
    """升降雙標半格：Rectangle 鋪滿該半，三字置中。不是小 pill。"""
    sbg, sfg = _status_badge_colors(bg, fg)
    x, y, w, h = box
    ax.add_patch(
        patches.Rectangle(
            (x, y), w, h, facecolor=sbg, edgecolor="none", lw=0, zorder=2.5
        )
    )
    ax.text(
        xy[0], xy[1], text, fontproperties=_fp(fs, "bold"),
        color=sfg, ha="center", va="center", zorder=3,
    )


def _pill(ax, cx, cy, text, bg, fg, w=11.2, h=2.15, fs=10, z=3, rounding=None):
    if not text or text in ("No", "—", "nan"):
        ax.text(cx, cy, "No", fontproperties=_fp(11), color="#9e9e9e", ha="center", va="center", zorder=z + 1)
        return
    # 短 pill 不能用固定 0.45 圓角，會變成圓點把「最低溫／未新低」吃掉。
    r = rounding if rounding is not None else min(0.18, max(0.08, float(h) * 0.28))
    ax.add_patch(
        patches.FancyBboxPatch(
            (cx - w / 2, cy - h / 2),
            w,
            h,
            boxstyle=f"round,pad=0,rounding_size={r}",
            facecolor=bg,
            edgecolor=bg,
            linewidth=0,
            zorder=z,
        )
    )
    ax.text(cx, cy, text, fontproperties=_fp(fs, "bold"), color=fg, ha="center", va="center",
            zorder=z + 1)


def _card_ohlc_tuple(card: dict, last: dict | None = None):
    """收盤左手邊小 K 用的開高低收／昨收。缺一根就不畫。"""
    src = last or {}

    def g(*keys):
        for k in keys:
            v = src.get(k) if src else None
            if v is None and card:
                v = card.get(k)
            try:
                f = float(v)
                if f == f and f > 0:
                    return f
            except (TypeError, ValueError):
                pass
        return None

    o, hi, lo, cl = g("open"), g("high"), g("low"), g("close")
    prev = g("prev_close", "yesterday_close")
    if None in (o, hi, lo, cl):
        return None
    return o, hi, lo, cl, prev


def _paint_title_stamp(ax, tw, C, brand_x, title_cy, stamp, clock_line, ohlc=None):
    """右上日期時鐘。今日小 K 畫在收盤價「收盤」左邊，不畫在標題列。"""
    del ohlc
    stamp = str(stamp or "")
    ax.text(
        brand_x, title_cy, stamp, fontproperties=_fp(11.2),
        color="#FFE082" if clock_line else "#C5D0E8", ha="right", va="center", zorder=3,
    )


def _draw_mini_candle(ax, x, y, w, h, open_, high, low, close, prev_close=None):
    """表頭今K縮圖：色跟較昨日漲跌同（漲紅跌綠），與價數字一致。

    主圖日K／量柱仍走陽紅陰綠（收相對開）；這裡不准再跟主圖分叉，
    否則同一檔查股相簿縮圖會有的綠有的紅。
    """
    from decision_card_signals import candle_up_taiwan

    o, hi, lo, cl = float(open_), float(high), float(low), float(close)
    try:
        from live_quote import sanitize_ohlc

        o, hi, lo, cl = sanitize_ohlc(o, hi, lo, cl)
    except Exception:
        pass
    rng = hi - lo
    if rng <= 0:
        rng = max(abs(cl) * 0.01, 0.01)
        hi = max(hi, cl, o) + rng / 2
        lo = min(lo, cl, o) - rng / 2
        rng = hi - lo

    def py(p):
        return y + (float(p) - lo) / rng * h

    color = "#FF7A85" if candle_up_taiwan(cl, prev_close, o) else "#4ADE80"
    cx = x + w / 2
    ax.plot([cx, cx], [py(lo), py(hi)], color=color, linewidth=2.4, solid_capstyle="round", zorder=4)
    body_lo, body_hi = py(min(o, cl)), py(max(o, cl))
    bh = max(body_hi - body_lo, h * 0.04)
    bw = w * 0.62
    ax.add_patch(
        patches.Rectangle(
            (cx - bw / 2, body_lo),
            bw,
            bh,
            facecolor=color,
            edgecolor=color,
            linewidth=0.4,
            zorder=5,
        )
    )


def horizon_low_cells(card: dict) -> list:
    """120／240／480 日收盤低；有數字就畫第二排。"""
    out = []
    for days, pk, dk in (
        (120, "l120", "dist_l120"),
        (240, "l240", "dist_l240"),
        (480, "l480", "dist_l480"),
    ):
        px_f, dist_f = _finite_num(card.get(pk)), _finite_num(card.get(dk))
        if px_f is None or dist_f is None or px_f <= 0:
            continue
        out.append((f"{days}低", px_f, dist_f))
    return out


def _fmt_dist(val) -> str:
    v = _finite_num(val)
    if v is None:
        return "—"
    return f"{v:+.1f}%"


def _fmt_dist_short(val) -> str:
    """漲跌幅緊湊寫法：破百的小數點是雜訊，去掉才排得進一列三個數字。"""
    v = _finite_num(val)
    if v is None:
        return "—"
    return f"{v:+.0f}%" if abs(v) >= 100 else f"{v:+.1f}%"


def _month_growth_token_color(tok: str, C) -> str:
    """近三月營收增減％：正＝紅（up）、負＝綠（down）；其餘維持淡墨。"""
    s = str(tok or "").strip()
    if not s:
        return C["ink_soft"]
    # 只上色月增／年增／累年增這類％，狀態句不動
    if not any(k in s for k in ("月增", "年增", "累年增", "月減")):
        return C["ink_soft"]
    if "減" in s or "-" in s:
        return C["down"]
    if "+" in s:
        return C["up"]
    return C["ink_soft"]


def _paint_right_growth_line(ax, rx: float, y: float, text: str, *, fs: float, C) -> None:
    """近三月營收下行：全形空白切開，右對齊逐段上色（正紅負綠）。"""
    parts = [p for p in str(text or "").split("　") if p]
    if not parts:
        return
    try:
        fig_w = float(ax.figure.get_figwidth() or 7.2)
    except Exception:
        fig_w = 7.2
    sep = _text_w("　", fs, fig_w, 400)
    cursor = float(rx)
    for part in reversed(parts):
        pw = _text_w(part, fs, fig_w, 400)
        ax.text(
            cursor,
            y,
            part,
            fontproperties=_fp(fs, "normal"),
            color=_month_growth_token_color(part, C),
            ha="right",
            va="center",
            zorder=4,
        )
        cursor -= pw + sep


def _split_month_growth_and_note(text: str) -> tuple[str, str]:
    """月營收下半：月增／年增／累年增％一行；其餘白話說明一行。"""
    growth: list[str] = []
    notes: list[str] = []
    for part in (p for p in str(text or "").split("　") if p):
        if any(k in part for k in ("月增", "年增", "累年增", "月減")):
            growth.append(part)
        else:
            notes.append(part)
    return "　".join(growth), "　".join(notes)


def _paint_month_revenue_row(
    ax,
    x: float,
    y: float,
    w: float,
    h: float,
    lab: str,
    amount: str,
    narrative: str,
    *,
    C,
    lab_fs: float = 11.5,
    amount_fs: float = 13.0,
    narr_fs: float = 11.5,
) -> None:
    """近窗月營收一列：左標｜中兩行（月增％／說明）｜最右營收框。

    只有一行說明時仍用兩行高度，該行垂直置中；右側營收框維持垂直置中。
    """
    ax.add_patch(patches.FancyBboxPatch(
        (x, y), w, h, boxstyle="round,pad=0,rounding_size=0.45",
        facecolor=C["white"], edgecolor=C["line"], linewidth=0.9, zorder=3))
    mid = y + h / 2
    lx = x + 1.45
    try:
        fig_w = float(ax.figure.get_figwidth() or 7.2)
    except Exception:
        fig_w = 7.2
    lab_s = str(lab or "")
    amt = str(amount or "").strip() or "—"
    ax.text(lx, mid, lab_s, fontproperties=_fp(lab_fs, "normal"), color=C["ink_soft"],
            ha="left", va="center", zorder=4)
    # 最右營收框：金額垂直置中
    afs = float(amount_fs)
    amt_w = _text_w(amt, afs, fig_w, 800)
    while amt_w > max(8.0, w * 0.28) and afs > 10.0:
        afs -= 0.3
        amt_w = _text_w(amt, afs, fig_w, 800)
    box_pad_x, box_pad_y = 1.15, 1.05
    box_w = amt_w + 2 * box_pad_x
    box_h = min(h - 1.1, max(4.2, afs * 0.42 + 2 * box_pad_y))
    box_x = x + w - 1.05 - box_w
    box_y = mid - box_h / 2
    ax.add_patch(patches.FancyBboxPatch(
        (box_x, box_y), box_w, box_h,
        boxstyle="round,pad=0,rounding_size=0.4",
        facecolor="#F7F9FC", edgecolor="#D7DEE8", linewidth=0.85, zorder=4))
    ax.text(box_x + box_w / 2, mid, amt, fontproperties=_fp(afs, "bold"),
            color=C["ink"], ha="center", va="center", zorder=5)
    growth, note = _split_month_growth_and_note(narrative)
    narr_rx = box_x - 1.05
    lab_w = _text_w(lab_s, lab_fs, fig_w, 400)
    narr_avail = max(6.0, narr_rx - (lx + lab_w + 1.2))

    def _fit_narr(txt: str, fs0: float) -> float:
        fs = float(fs0)
        while fs > 8.5 and _text_w(txt, fs, fig_w, 400) > narr_avail:
            fs -= 0.25
        return fs

    lines = [ln for ln in (growth, note) if ln]
    if not lines:
        return
    if len(lines) == 1:
        # 單行說明：兩行高度內垂直置中
        fs = _fit_narr(lines[0], narr_fs)
        _paint_right_growth_line(ax, narr_rx, mid, lines[0], fs=fs, C=C)
    else:
        fs_g = _fit_narr(lines[0], narr_fs)
        fs_n = _fit_narr(lines[1], max(10.0, narr_fs - 0.5))
        _paint_right_growth_line(ax, narr_rx, mid + _LR_PRIM_DY, lines[0], fs=fs_g, C=C)
        _paint_right_growth_line(ax, narr_rx, mid - _LR_SEC_DY, lines[1], fs=fs_n, C=C)


def _paint_lr_box(
    ax, x, y, w, h, lab, primary, secondary=None, *,
    lab_c, prim_c, sec_c=None, fc, ec, lab_fs=11.0, prim_fs=15.0, sec_fs=10.0,
    value_ha: str = "right",
):
    """一格左右齊線：標籤靠左細字；數字預設靠右（單位對齊）。

    value_ha=\"left\"：兩行值首字左對齊（少數特例）；介紹卡基本面一律 right。
    """
    C = _CARD
    if fc in (C["white"], C["panel"], C.get("neutral_bg"), C.get("zebra")):
        ec = C["line"]
    ax.add_patch(patches.FancyBboxPatch(
        (x, y), w, h, boxstyle="round,pad=0,rounding_size=0.45",
        facecolor=fc, edgecolor=ec, linewidth=0.9, zorder=3))
    mid = y + h / 2
    lx, rx = x + 1.45, x + w - 1.45
    try:
        fig_w = float(ax.figure.get_figwidth() or 7.2)
    except Exception:
        fig_w = 7.2
    lab_s = str(lab or "")
    prim = str(primary or "")
    lab_w = _text_w(lab_s, lab_fs, fig_w, 400)
    avail = max(8.0, w - 2.9 - lab_w - 1.2)
    pfs = float(prim_fs)
    while _text_w(prim, pfs, fig_w, 800) > avail and pfs > 10.0:
        pfs -= 0.35
    ax.text(lx, mid, lab_s, fontproperties=_fp(lab_fs, "normal"), color=lab_c,
            ha="left", va="center", zorder=4)
    # 兩行左對齊時，值從標籤右緣＋縫開始，融資／融券首字同 x
    vx = lx + lab_w + 1.35
    use_left = str(value_ha or "right").lower() == "left"
    if secondary:
        sec = str(secondary)
        sfs = float(sec_fs)
        while _text_w(sec, sfs, fig_w, 400) > avail and sfs > 8.0:
            sfs -= 0.3
        if _text_w(sec, sfs, fig_w, 400) > avail:
            cut = sec
            while cut and _text_w(cut + "…", sfs, fig_w, 400) > avail:
                cut = cut[:-1]
            sec = (cut + "…") if cut else ""
        if use_left:
            ax.text(vx, mid + _LR_PRIM_DY, prim, fontproperties=_fp(pfs, "bold"),
                    color=prim_c, ha="left", va="center", zorder=4)
            if sec:
                ax.text(vx, mid - _LR_SEC_DY, sec, fontproperties=_fp(sfs, "normal"),
                        color=sec_c if sec_c is not None else prim_c, ha="left", va="center", zorder=4)
        else:
            ax.text(rx, mid + _LR_PRIM_DY, prim, fontproperties=_fp(pfs, "bold"),
                    color=prim_c, ha="right", va="center", zorder=4)
            if sec:
                ax.text(rx, mid - _LR_SEC_DY, sec, fontproperties=_fp(sfs, "normal"),
                        color=sec_c if sec_c is not None else prim_c, ha="right", va="center", zorder=4)
    else:
        if use_left:
            ax.text(vx, mid, prim, fontproperties=_fp(pfs, "bold"),
                    color=prim_c, ha="left", va="center", zorder=4)
        else:
            ax.text(rx, mid, prim, fontproperties=_fp(pfs, "bold"),
                    color=prim_c, ha="right", va="center", zorder=4)


def _vol_rank_lr_lines(text: str):
    """量排名右欄兩行：第 N 名在上、窗口在下。"""
    s = str(text or "—").strip()
    if " · " in s:
        a, b = s.split(" · ", 1)
        return a.strip(), b.strip()
    idx = s.find("第")
    if idx > 0:
        return s[idx:].strip(), s[:idx].strip()
    return s, None


# 決策卡色票集中一處：要換配色只改這裡，版面計算不動。
_CARD = {
    "page": "#F5F6F8",
    "panel": "#FFFFFF",
    "line": "#E6E7E9",
    "shadow": "#D8DCE3",
    "navy": "#1E293B",
    "navy_soft": "#9FB3D9",
    "tag": "#C2185B",
    "ink": "#111827",
    "ink_soft": "#5B6472",
    "ink_mute": "#98A2B3",
    "hi_ink": "#AD1457",
    "hi_line": "#F2B4CB",
    "hi_fill": "#FFF0FF",
    "cut_fill": "#F9A8D4",
    "cut_line": "#DB2777",
    "lo_ink": "#166534",
    "lo_line": "#86EFAC",
    "lo_fill": "#DCFCE7",
    "lo_hit_fill": "#BBF7D0",
    "lo_hit_line": "#4CAF50",
    "up": "#D81B60",
    "down": "#00695C",
    "limit_up_bg": "#C62828",
    "limit_down_bg": "#2E7D32",
    "limit_fg": "#FFFFFF",
    # 白字要壓在上面的底色壓深一階，對白色至少 5:1 對比。
    "pill_hi": "#AD1457",
    "pill_lo": "#2E7D32",
    "tbl_hdr": "#F3F4F6",
    "tbl_line": "#D2D3D7",
    "tbl_ink": "#4B5563",
    "zebra": "#FFFFFF",
    "neutral_bg": "#FFFFFF",
    "neutral_fg": "#4B5563",
    "temp_hot_bg": "#FFE4FF",
    "temp_hot_fg": "#9D174D",
    "temp_warm_bg": "#FBC7D8",
    "temp_warm_fg": "#9B1145",
    "temp_compress_bg": "#0D47A1",
    "temp_compress_fg": "#FFFFFF",
    "price_not_low_bg": "#E65100",
    "price_not_low_fg": "#FFFFFF",
    "vol_hi_bg": "#F8BBD0",
    "vol_hi_fg": "#880E4F",
    "white": "#FFFFFF",
}


def _row_profit(row):
    if row is None:
        return None
    try:
        v = row.get("profit_pct") if hasattr(row, "get") else None
        if v is not None and v != "":
            return float(v)
    except (TypeError, ValueError, AttributeError):
        pass
    raw = ""
    try:
        raw = str(row.get("獲利") or "")
    except Exception:
        raw = ""
    raw = raw.replace("%", "").replace("+", "").strip()
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _parse_temp_n(val) -> float:
    s = str(val or "").replace(" °C", "").replace("°C", "").strip()
    if s in ("", "—", "-"):
        return 0.0
    try:
        return float(s)
    except (TypeError, ValueError):
        return 0.0


def _price_at_window_low(i: int, closes: list, w0: int, tol: float = 0.002) -> bool:
    """近窗內收盤是否貼齊波段低（容許千分之二）。"""
    try:
        seg = [float(closes[j]) for j in range(w0, i + 1) if float(closes[j]) > 0]
        if not seg:
            return False
        return float(closes[i]) <= min(seg) * (1.0 + tol)
    except (TypeError, ValueError, IndexError):
        return False


def _price_at_window_high(i: int, closes: list, w0: int, tol: float = 0.002) -> bool:
    """近窗內收盤是否貼齊波段高（容許千分之二）。"""
    try:
        seg = [float(closes[j]) for j in range(w0, i + 1) if float(closes[j]) > 0]
        if not seg:
            return False
        return float(closes[i]) >= max(seg) * (1.0 - tol)
    except (TypeError, ValueError, IndexError):
        return False


# 溫度升降：日對日 °C 變化分階（顯示用，不是買訊）。
# 門檻取樣自多檔決策卡 Δ 分布：升溫中位≈5.7、p80≈13.4。
TEMP_WARM_EPS = 0.25
TEMP_WARM_FAST_DELTA = 5.0
TEMP_WARM_SHARP_DELTA = 12.0


def compute_temp_trend_labels(
    temp_nums: list,
    closes: list | None = None,
    window: int = 20,
) -> tuple[list, list]:
    """溫度升降溫標籤。空訊號寫 No（作者卡同字），不要畫 pill。

    低檔：溫度創窗內低 → 主標「最低溫」；股價未創低則註記「價未新低」。
    高檔：股價創窗內高但溫度已降、未創新高 → 降溫＋價溫背離（領先指標，少追）。
    升溫／降溫依日對日 °C 變化分「急／快／普通」（見 TEMP_WARM_* 常數）。
    """
    labels: list = []
    notes: list = []
    closes = closes or []
    for i, t in enumerate(temp_nums):
        if t < 0:
            labels.append("No")
            notes.append("")
            continue
        prev = temp_nums[i - 1] if i > 0 and temp_nums[i - 1] >= 0 else t
        w0 = max(0, i - window + 1)
        seg = [x for x in temp_nums[w0 : i + 1] if x >= 0]
        if len(seg) < 2:
            labels.append("No")
            notes.append("")
            continue
        wmin, wmax = min(seg), max(seg)
        tol = 0.2
        at_max = t >= wmax - tol
        at_min = t <= wmin + tol
        delta = float(t) - float(prev)
        if at_max and not at_min:
            labels.append("最高溫")
            notes.append("")
        elif at_min and not at_max:
            # CaryBot 這格寫「最低溫」；價未新低只當註記，不另造「溫度壓縮」主標。
            labels.append("最低溫")
            notes.append("價未新低" if closes and not _price_at_window_low(i, closes, w0) else "")
        elif delta >= TEMP_WARM_SHARP_DELTA:
            labels.append("升溫急")
            notes.append("")
        elif delta >= TEMP_WARM_FAST_DELTA:
            labels.append("升溫快")
            notes.append("")
        elif delta > TEMP_WARM_EPS:
            labels.append("升溫")
            notes.append("")
        elif delta <= -TEMP_WARM_SHARP_DELTA:
            labels.append("降溫急")
            note = ""
            if closes and _price_at_window_high(i, closes, w0):
                note = "價溫背離"
            notes.append(note)
        elif delta <= -TEMP_WARM_FAST_DELTA:
            labels.append("降溫快")
            note = ""
            if closes and _price_at_window_high(i, closes, w0):
                note = "價溫背離"
            notes.append(note)
        elif delta < -TEMP_WARM_EPS:
            labels.append("降溫")
            note = ""
            if closes and _price_at_window_high(i, closes, w0):
                note = "價溫背離"
            notes.append(note)
        else:
            labels.append("No")
            notes.append("")
    return labels, notes


def temp_trend_heat_bucket(label: str, *, note: str = "") -> str:
    """升降主標 → 態度／大量區 caption 用的 heat 桶。

    升溫急／快／普通都算 ``up``；降溫急／快／普通都算 ``down``。
    顯示分階不准變成第二套買訊；靜默對質也不用這桶改勝率。
    """
    if str(note or "").strip() == "價溫背離":
        return "diverge"
    lab = str(label or "").strip()
    if lab == "最高溫":
        return "peak"
    if lab == "最低溫":
        return "floor"
    if lab in ("升溫", "升溫快", "升溫急"):
        return "up"
    if lab in ("降溫", "降溫快", "降溫急"):
        return "down"
    if lab in ("No", "—", ""):
        return "flat"
    return ""


def temp_trend_cell_style(label: str, base: str):
    """升降欄：升溫／升溫快／升溫急粉紅分階；最高溫最深紅；降溫綠分階。字走深底白／淺底深。"""
    C = _CARD
    base = base or C["white"]
    lab = str(label or "No")
    if is_blank_card_signal(lab):
        return base, C["ink_mute"]
    if lab == "最高溫":
        bg = C["pill_hi"]
        return bg, cell_ink_on_wash(bg, C["white"])
    if lab == "升溫急":
        bg = "#EC407A"
        return bg, cell_ink_on_wash(bg, C["white"])
    if lab == "升溫快":
        bg = "#F48FB1"
        return bg, cell_ink_on_wash(bg, C["temp_hot_fg"])
    if lab == "升溫":
        bg = "#F8BBD0"
        return bg, cell_ink_on_wash(bg, C["temp_warm_fg"])
    if lab == "溫度壓縮":
        bg = C["temp_compress_bg"]
        return bg, cell_ink_on_wash(bg, C["temp_compress_fg"])
    if lab == "最低溫":
        bg = C["pill_lo"]
        return bg, cell_ink_on_wash(bg, C["white"])
    if lab == "降溫急":
        bg = "#2E7D32"
        return bg, cell_ink_on_wash(bg, C["white"])
    if lab == "降溫快":
        bg = "#66BB6A"
        return bg, cell_ink_on_wash(bg, C["lo_ink"])
    if lab == "降溫":
        bg = "#C8E6C9"
        return bg, cell_ink_on_wash(bg, C["lo_ink"])
    return base, C["ink_mute"]


def temp_trend_note_cell_style(note: str, base: str):
    """升降註：價未新低／價溫背離等高對比小字。"""
    C = _CARD
    n = str(note or "")
    if n == "價未新低":
        return C["price_not_low_bg"], C["price_not_low_fg"]
    if n == "價溫背離":
        return C["temp_hot_bg"], C["temp_hot_fg"]
    return base or C["white"], C["ink_mute"]


def _trim_lookup_badges(badges: list, monthly: str = "") -> list:
    """查股徽章最多 5；優先保留低估名單／剛離零／貼零，其次月K。爆量換手不上卡。"""
    out = []
    for b in list(badges or []):
        b = str(b or "").strip()
        if not b or "None" in b or b in out:
            continue
        # 舊「爆量換手」已撤出話筒面（代理偏鬆、易誤讀）
        if "爆量換手" in b or "大量換手" in b:
            continue
        out.append(b)
    monthly = str(monthly or "").strip()
    if monthly and monthly not in out:
        out.append(monthly)
    keep_uv = next((b for b in out if "低估" in b), "")
    keep_lz = next((b for b in out if b in ("獲利剛離零", "獲利貼零觀察")), "")
    if len(out) > 5:
        reserved = [b for b in (keep_uv, keep_lz, monthly) if b]
        # 去重保留序
        seen = set()
        reserved_u = []
        for b in reserved:
            if b not in seen:
                seen.add(b)
                reserved_u.append(b)
        reserved = reserved_u[:3]
        core = [b for b in out if b not in reserved][: 5 - len(reserved)]
        merged = []
        for b in reserved + core:
            if b and b not in merged:
                merged.append(b)
        out = merged[:5]
    return out[:5] or ["整理格局"]


def _badge_style(text: str):
    """徽章：狀態用實心白字；已除權這類事實才白底描邊。"""
    C = _CARD
    t = str(text or "")
    if any(k in t for k in ("除息", "除權", "已除權")):
        return C["white"], C["neutral_fg"]
    if t.startswith("月K"):
        return C["navy"], C["white"]
    if "低估名單" in t:
        # 估值折價大：葉綠底；估值≠買訊
        return "#2E7D32", C["white"]
    if "低估觀察" in t:
        return "#558B2F", C["white"]
    if t in ("獲利剛離零",):
        return C["pill_lo"], C["white"]
    if t in ("獲利貼零觀察",):
        return C["navy"], C["white"]
    hot_keys = ("創", "新高", "少追", "過熱", "多頭", "上坡", "突破", "注意", "背離")
    cold_keys = ("低", "冷", "超跌", "止跌", "下坡", "箱型")
    if any(k in t for k in hot_keys) or ("高" in t and "低" not in t):
        return C["pill_hi"], C["white"]
    if any(k in t for k in cold_keys):
        return C["pill_lo"], C["white"]
    if any(k in t for k in ("均量", "過小", "整理", "格局")):
        return C["navy"], C["white"]
    return C["white"], C["neutral_fg"]


def _status_badge_colors(bg, fg):
    """表格狀態格改實心白字，不要整格淡底。"""
    C = _CARD
    if fg == C["white"] and bg not in (C["white"], C["panel"], C["neutral_bg"], None, ""):
        return bg, fg
    if bg in (C["hi_fill"], C["temp_hot_bg"], C["temp_warm_bg"], C["vol_hi_bg"]):
        return C["pill_hi"], C["white"]
    if bg in (C["lo_fill"], C["lo_hit_fill"]):
        return C["pill_lo"], C["white"]
    if bg in (C["temp_compress_bg"], C["price_not_low_bg"], C["navy"], C["pill_hi"], C["pill_lo"]):
        return bg, C["white"]
    return bg, fg


def _glance_kv_pill(bg, fg):
    """介紹圖 pill 沒有整格墊底：白字壓在淺綠／淡粉上會消失，改實心底。"""
    C = _CARD
    try:
        if fg == C["white"] and bg and _wcag(fg, bg) < 4.5:
            if bg in (C["lo_fill"], C["lo_hit_fill"], C["pill_lo"]):
                return C["pill_lo"], C["white"]
            if bg in (C["hi_fill"], C["temp_hot_bg"], C["temp_warm_bg"], C["vol_hi_bg"], C["pill_hi"]):
                return C["pill_hi"], C["white"]
            return C["navy"], C["white"]
    except Exception:
        pass
    return bg, fg


def profit_cell_style(profit, prev_profit=None, base: str = "#FFFFFF"):
    """獲利格：0.0% 深綠白字、0.x% 實綠底紅字、1%～未滿 8% 白底紅字、再高粉紅漸層。

    字色跟對比走；prev_profit 保留給呼叫端。高檔連續色見 _profit_heat_draw。
    """
    del prev_profit
    C = _CARD
    base = base or C["white"]
    try:
        p = float(profit)
    except (TypeError, ValueError):
        return base, C["ink"]
    try:
        from decision_card_signals import is_profit_display_zero, profit_display_leave_zero_band

        if is_profit_display_zero(p):
            # 貼零用夠深的綠，白字才對得上「深底白字」
            return C["pill_lo"], cell_ink_on_wash(C["pill_lo"], C["white"])
        if profit_display_leave_zero_band(p):
            return C["lo_hit_fill"], cell_ink_on_wash(C["lo_hit_fill"], C["up"])
    except Exception:
        if p <= 0.05:
            return C["pill_lo"], cell_ink_on_wash(C["pill_lo"], C["white"])
        if 0.05 < p < 0.95:
            return C["lo_hit_fill"], cell_ink_on_wash(C["lo_hit_fill"], C["up"])
    if p >= 40:
        return C["pill_hi"], cell_ink_on_wash(C["pill_hi"], C["white"])
    if p >= 20:
        return C["hi_fill"], cell_ink_on_wash(C["hi_fill"], C["up"])
    if p >= 8:
        return C["temp_warm_bg"], cell_ink_on_wash(C["temp_warm_bg"], C["up"])
    return base, signed_pct_ink(p)


def hl_cell_style(hl: str, base: str):
    """高低欄底色：高＝高色、低＝低色、No＝列底。"""
    C = _CARD
    base = base or C["white"]
    hl = str(hl or "")
    if "高" in hl:
        return C["hi_fill"], C["pill_hi"]
    if "低" in hl:
        return C["lo_fill"], C["lo_ink"]
    return base, C["ink_mute"]


def alert_cell_style(alert: str, base: str):
    """預警：最高價最深紅白字；K20高中粉；5高／10高淡粉深字；低檔綠階深淺。"""
    C = _CARD
    base = base or C["white"]
    a = str(alert or "")
    if is_blank_card_signal(a):
        return base, C["ink_mute"]
    if a == "最高價":
        bg = C["pill_hi"]
        return bg, cell_ink_on_wash(bg, C["white"])
    if a == "K20高":
        bg = "#F48FB1"
        return bg, cell_ink_on_wash(bg, C["white"])
    if "高" in a and "低" not in a:
        bg = "#FCE4EC"
        return bg, cell_ink_on_wash(bg, C["pill_hi"])
    if a in ("60低", "K20低"):
        bg = "#81C784"
        return bg, cell_ink_on_wash(bg, C["lo_ink"])
    if "低" in a:
        bg = "#C8E6C9"
        return bg, cell_ink_on_wash(bg, C["lo_ink"])
    return base, C["ink_mute"]


def temp_cell_style(temp_n, base: str):
    """溫度熱圖跟原作走：~36°C 薄荷綠，~73°C 才洋紅。0°C 也綠底，不要留白。"""
    C = _CARD
    base = base or C["white"]
    try:
        t = float(temp_n)
    except (TypeError, ValueError):
        return base, C["neutral_fg"]
    if t < 0:
        return base, C["neutral_fg"]
    if t >= 80:
        return C["pill_hi"], C["white"]
    if t >= 70:
        return C["temp_hot_bg"], C["temp_hot_fg"]
    if t >= 55:
        return C["temp_warm_bg"], C["temp_warm_fg"]
    if t >= 28:
        return C["lo_fill"], C["lo_ink"]
    return C["lo_fill"], C["lo_ink"]


def vol_rank_cell_style(rank, base: str):
    """測試／摘要用分桶；畫面連續色走 _vol_heat_draw。"""
    C = _CARD
    base = base or C["white"]
    try:
        r = int(rank)
    except (TypeError, ValueError):
        return base, C["neutral_fg"]
    if r <= 10:
        return _vol_heat_draw(r, base)
    return C["neutral_bg"], C["neutral_fg"]


def bias_cell_style(bias, base: str):
    """月乖離：正紅負綠字、不洗格底。0.0% 也綠（作者 −0.0% 同色）。"""
    C = _CARD
    base = base or C["white"]
    try:
        b = float(bias)
    except (TypeError, ValueError):
        return base, C["ink"]
    return base, signed_pct_ink(b)


def price_cell_style(hl: str, base: str, alert: str = ""):
    """股價格：預設白底深字。真漲停／跌停由呼叫端用 quote_limit_* 整格洗，不准最高價／最高溫染底。"""
    C = _CARD
    del hl, alert
    return (base or C["white"]), C["ink"]


def _card_text_w(text, fs: float, fig_w: float) -> float:
    """粗估字串寬度（資料座標）：中日韓字一個 em，半角約 0.55 em。量不到真實字寬時的退路。"""
    em = fs / (fig_w / 100.0 * 72.0)
    return sum(1.0 if ord(ch) > 0x2E80 else 0.55 for ch in str(text)) * em


@lru_cache(maxsize=8192)
def _glyph_w_pt(text: str, fs: float, weight: int) -> float:
    """字串的前進寬度（點）。matplotlib 對齊用的是前進寬度，
    用墨跡寬度算會少 10% 以上，右對齊的數字就會往左吃掉間距。"""
    try:
        # 必須跟 savefig／Agg draw 同一把 mpl_render；分鎖會踩爆 FreeType。
        with mpl_render():
            font = _ft_font(weight)
            font.set_size(fs, 72)
            font.set_text(text)
            return float(font.get_width_height()[0]) / 64.0
    except Exception:
        return 0.0


def _title_listing_and_industry(card: dict):
    """市場別當 lead、跨族／最細標當產業；長標不要跟籌碼K整條鏈疊在同一列。"""
    etf_kind = str(card.get("etf_kind") or "").strip()
    industry = "" if etf_kind else str(card.get("industry") or "").strip()
    fine = "" if etf_kind else str(card.get("fine_industry") or "").strip()
    listing = str(card.get("listing") or "").strip()
    try:
        from universe import split_listing_face

        lead, rest = split_listing_face(listing)
    except Exception:
        lead, rest = listing, ""
    if rest:
        listing = lead
        industry = rest
    elif fine and fine != industry and fine not in listing:
        industry = fine
    elif fine and fine in listing:
        industry = ""
    return listing, industry, etf_kind


def _title_event_text(card: dict) -> str:
    """標題列：剛發生的官方除息／除權優先，其次才是下次事件。"""
    return str((card or {}).get("ex_gap_label") or (card or {}).get("next_event") or "").strip()


def fit_title_bar_extras(industry: str, event: str, avail: float, tw, *, gap: float = 1.8, news: str = "", lead: str = ""):
    """股名右側：ETF 類型固定先放；最近一件其次，產業、報導則數有空再放。報導不是買賣訊。"""
    out = []
    remaining = float(avail or 0)
    lead = str(lead or "").strip()
    event = str(event or "").strip()
    industry = str(industry or "").strip()
    if lead and industry and (industry == lead or industry in lead):
        industry = ""
    news = str(news or "").strip()
    if lead:
        fs = 12.0
        while fs >= 9.0 and tw(lead, fs) + 0.2 > remaining:
            fs -= 0.5
        if tw(lead, fs) + 0.2 <= remaining:
            out.append((lead, fs, "#FFE082"))
            remaining -= tw(lead, fs) + gap
    if event:
        fs = 11.0
        while fs >= 8.5 and tw(event, fs) + 0.2 > remaining:
            fs -= 0.5
        if tw(event, fs) + 0.2 <= remaining:
            out.append((event, fs, "#FDE68A"))
            remaining -= tw(event, fs) + gap
    if industry:
        fs = 12.0
        while fs >= 8.0 and tw(industry, fs) + 0.2 > remaining:
            fs -= 0.5
        if tw(industry, fs) + 0.2 <= remaining:
            out.append((industry, fs, "#FFE082"))
            remaining -= tw(industry, fs) + gap
    if news:
        fs = 11.0
        while fs >= 8.5 and tw(news, fs) + 0.2 > remaining:
            fs -= 0.5
        if tw(news, fs) + 0.2 <= remaining:
            out.append((news, fs, "#B3E5FC"))
    return out


def _text_w(text, fs: float, fig_w: float, weight=700) -> float:
    """真實字寬（資料座標）。估算會差幾個百分比，排一列四個數字就會擠在一起。"""
    s = str(text)
    if not s.strip():
        return 0.0
    pt = _glyph_w_pt(s, round(float(fs), 1), int(weight))
    if pt <= 0:
        return _card_text_w(s, fs, fig_w)
    return pt / 72.0 / (fig_w / 100.0)


def _wrap_fit(text, fs: float, max_w: float, fig_w: float, weight=800, min_fill=0.0) -> list:
    """依資料座標寬度折行；優先在全形空白切開，避免「（0.9%）」被拆成兩行。"""
    s = str(text or "").replace("\n", " ").strip()
    if not s:
        return []

    def tw(x):
        return _text_w(x, fs, fig_w, weight)

    if tw(s) <= max_w:
        return [s]

    def pack(parts, sep):
        lines, buf = [], ""
        for part in parts:
            if not str(part):
                continue
            trial = part if not buf else buf + sep + part
            if buf and tw(trial) > max_w:
                lines.append(buf)
                buf = part
            else:
                buf = trial
        if buf:
            lines.append(buf)
        return lines

    chunks = s.split("　") if "　" in s else [s]
    lines = pack(chunks, "　")
    out = []
    for ln in lines:
        if tw(ln) <= max_w:
            out.append(ln)
            continue
        bits = []
        buf = ""
        i, n = 0, len(ln)
        while i < n:
            ch = ln[i]
            if ch in "（(" :
                j = i + 1
                while j < n and ln[j] not in "）)":
                    j += 1
                if j < n:
                    j += 1
                token = ln[i:j]
                trial = buf + token
                if buf and tw(trial) > max_w:
                    bits.append(buf)
                    buf = token
                else:
                    buf = trial
                i = j
                continue
            trial = buf + ch
            if buf and tw(trial) > max_w:
                cut = max((k for k, c in enumerate(buf) if c in "，。；、"), default=-1)
                if cut >= 2 and cut < len(buf) - 1:
                    if min_fill <= 0 or tw(buf[: cut + 1]) >= max_w * float(min_fill):
                        bits.append(buf[: cut + 1])
                        buf = buf[cut + 1 :] + ch
                        continue
                bits.append(buf)
                buf = ch
            else:
                buf = trial
            i += 1
        if buf:
            bits.append(buf)
        out.extend(bits)
    if len(out) >= 2:
        last, prev = out[-1], out[-2]
        if last[:1] in "。、；：）)%）":
            out[-2] = prev + last
            out.pop()
        elif 0 < len(last) <= 4 and len(prev) >= 8:
            take = 3 if len(prev) >= 12 else 2
            out[-1] = prev[-take:] + last
            out[-2] = prev[:-take]
            if not out[-2]:
                out.pop(-2)
    return [ln for ln in out if ln]


def _join_cjk_paras(note: str) -> str:
    """今日態度小字合成一段再折行，才撐得滿欄寬，不要一段一段都擠在左邊。"""
    paras = [p.strip() for p in str(note or "").split("\n") if p.strip()]
    if not paras:
        return ""
    out = paras[0]
    for p in paras[1:]:
        if out and out[-1] not in "。！？；":
            out += "。"
        out += p
    return out


def _stance_pane_plan(stance_txt: str, stance_note: str, tw, pad_x: float, fig_w: float) -> dict:
    """今日態度：短句才跟標題同一行；多段小字合成一段折滿欄寬，不要全擠左側。"""
    title = str(stance_txt or "今天先看表，先等").strip() or "今天先看表，先等"
    note = str(stance_note or "").strip()
    pane_w = 100.0
    chip_w = tw("今日態度", 11.0) + 3.2
    title_x = pad_x + 3.0 + chip_w + 1.6
    right = pane_w - pad_x - 2.4
    title_fs = 15.0
    while tw(title, title_fs) > max(8.0, right - title_x) and title_fs > 11.5:
        title_fs -= 0.3
    remain = right - (title_x + tw(title, title_fs)) - 2.2
    full_w = pane_w - 2 * pad_x - 5.2
    same_row = ""
    below: list = []
    if note:
        paras = [p.strip() for p in note.split("\n") if p.strip()]
        first = paras[0] if paras else ""
        rest = paras[1:]
        if not rest and remain >= 16.0 and tw(first, 11.2) <= remain:
            same_row = first
        else:
            blob = _join_cjk_paras(note)
            below = (_wrap_fit(blob, 11.2, full_w, fig_w, weight=700, min_fill=0.84) or [blob])[:2]
    note_dy = _STANCE_NOTE_STACK
    if same_row and not below:
        h = 4.6
    elif same_row:
        h = 4.6 + 0.70 + note_dy * len(below)
    else:
        h = 6.55 + note_dy * max(0, len(below) - 1)
    return {
        "chip_w": chip_w,
        "title_x": title_x,
        "title_fs": title_fs,
        "same_row": same_row,
        "below": below,
        "h": h,
        "right": right,
        "note_dy": note_dy,
        "full_w": full_w,
    }


def _face_stance_note(card: dict, sell_sub: str = "") -> str:
    """查股圖「今日態度」正文：對表的短句。不把前波高低日期整段塞進格子。"""
    try:
        from decision_card_signals import clip_stance_note, stance_explain, trim_stance_echo
    except Exception:
        return str(sell_sub or "").strip()
    title = str((card or {}).get("stance") or "")
    try:
        body = stance_explain(
            str((card or {}).get("stance_kind") or "wait"),
            sell_note=str(sell_sub or "").strip(),
            card=card,
        )
    except Exception:
        body = str(sell_sub or "").strip()
    vkind = str((card or {}).get("buy_verdict") or "")
    vnote = str((card or {}).get("buy_verdict_note") or "")
    if vkind == "no" and "低點線" in vnote and "低點線" not in str(body):
        body = "低點線破了，現在不要買。"
    try:
        body = trim_stance_echo(title, body)
    except Exception:
        pass
    return clip_stance_note(body)


def fit_label_value(labels, value, row_w, fig_w, *, fa=12.0, fb=15.0, gap=5.5,
                    weight=800, floor=9.5):
    """左標題右數值同一列：等比縮字級直到中間留得下 gap；還是撐不下就換較短的標題寫法。

    回傳 (採用的標題, 標題字級, 數值字級)。標題可傳由長到短的備選清單。
    """
    labels = [labels] if isinstance(labels, str) else list(labels)
    best = (labels[-1], fa, fb)
    for label in labels:
        la, lb = fa, fb
        while True:
            used = (_text_w(label, la, fig_w, weight)
                    + _text_w(value, lb, fig_w, weight) + gap)
            if used <= row_w:
                return label, la, lb
            if lb <= floor:
                best = (label, la, lb)
                break
            la, lb = la * 0.95, lb * 0.95
    return best


def fit_rows(rows, row_w, fig_w, *, fa=12.0, fb=15.0, gap=5.5, weight=800, floor=9.5):
    """同一區塊各列共用字級：取各列需求裡最小的那組，字高一致、右對齊的數字才會對齊。

    rows 是 (標題或標題備選, 數值) 的序列。回傳 (每列採用的標題, 標題字級, 數值字級)。
    """
    rows = list(rows)
    if not rows:
        return [], fa, fb
    picked = [
        fit_label_value(labels, value, row_w, fig_w, fa=fa, fb=fb,
                        gap=gap, weight=weight, floor=floor)
        for labels, value in rows
    ]
    ua = min(p[1] for p in picked)
    ub = min(p[2] for p in picked)
    out = []
    for (labels, value), fallback in zip(rows, picked):
        alts = [labels] if isinstance(labels, str) else list(labels)
        label = fallback[0]
        for alt in alts:
            if (_text_w(alt, ua, fig_w, weight)
                    + _text_w(value, ub, fig_w, weight) + gap) <= row_w:
                label = alt
                break
        out.append(label)
    return out, ua, ub


def _decision_card_stack_h(card: dict) -> float:
    """高低卡內容高度（資料座標）。介紹卡外框對齊 H×0.076。"""
    table = card.get("table")
    if table is None:
        table = []
    n = max(len(table), 1)
    extra_lows = False
    try:
        extra_lows = bool(horizon_low_cells(card))
    except Exception:
        extra_lows = False
    low_rows = 2 if extra_lows else 1
    pad_x = 2.6
    m_top, m_bot = 1.0, 1.35
    head_h = 5.7
    title_band, box_h, box_gap, pane_pad = 3.4, 7.4, 0.95, 1.05
    tbl_title_h, hdr_h, body_h = 3.5, 3.15, 5.05
    gap = 1.5
    badge_h, badge_gap = 3.05, 0.95
    sell_sub = ""
    try:
        from sell_discipline import apply_face_stance, sell_note_short

        apply_face_stance(card)
        sell_sub = sell_note_short(card)
    except Exception:
        sell_sub = ""
    try:
        from hold_prior_wave import attach_buy_verdict

        attach_buy_verdict(card)
    except Exception:
        pass
    stance_plan = _stance_pane_plan(
        str(card.get("stance") or "今天先看表，先等"),
        _face_stance_note(card, sell_sub),
        lambda t, fs, weight=900: _text_w(t, fs, CARD_FIG_W, weight),
        pad_x,
        CARD_FIG_W,
    )
    stance_h = float(stance_plan["h"])
    badges = _trim_lookup_badges(
        list(card.get("badges") or []),
        str(card.get("monthly_stage") or ""),
    )
    badges = [
        "長線多頭" if b == "多頭格局" else "長線空頭" if b == "空頭格局" else b
        for b in badges
    ]
    badge_w = [_text_w(b, 10.4, CARD_FIG_W, 900) + 3.4 for b in badges]
    badge_rows = _pack_badge_rows(list(zip(badges, badge_w)))
    try:
        from broker_points import visible_main_cost

        mc_val = visible_main_cost(card.get("main_cost"))
    except Exception:
        mc_val = None
    mc_line_h = 2.45 if mc_val is not None else 0.0
    price_h = (
        8.2 + len(badge_rows) * badge_h + (len(badge_rows) - 1) * badge_gap
        + mc_line_h + _ohlc_nav_extra_h(card)
    )
    hi_pane_h = title_band + pane_pad + box_h + pane_pad
    lo_pane_h = title_band + pane_pad + low_rows * box_h + (low_rows - 1) * box_gap + pane_pad
    return (
        m_top + head_h + gap + price_h + gap + stance_h + gap + hi_pane_h + gap + lo_pane_h
        + gap + tbl_title_h + hdr_h + n * body_h + m_bot
    )


def _fit_temperature_canvas(path: str) -> None:
    """20 日溫度表送出 1080×1920，跟基本面直立卡同一張 9:16 畫布。"""
    try:
        from PIL import Image
    except Exception:
        return
    try:
        im = Image.open(path).convert("RGB")
    except Exception:
        return
    w, h = im.size
    if w <= 0 or h <= 0:
        return
    im = im.resize((1080, max(1, int(round(h * 1080 / w)))), Image.Resampling.LANCZOS)
    if im.size != (1080, 1920):
        canvas = Image.new("RGB", (1080, 1920), (15, 23, 42))
        if im.size[1] > 1920:
            im = im.resize((1080, 1920), Image.Resampling.LANCZOS)
            canvas.paste(im, (0, 0))
        else:
            canvas.paste(im, (0, (1920 - im.size[1]) // 2))
        im = canvas
    im.save(path, "JPEG", quality=95, optimize=False, subsampling=0)


def render_decision_card_png(card: dict, save_path: str) -> str:
    """單張長圖：區塊由上往下堆疊，圖高跟內容走，Telegram 縮圖後仍能讀。

    Figure＋Agg 獨立 canvas；量字／savefig 仍走同一把 mpl_render（不准跟介紹圖真並行踩 FreeType）。
    memo 在進畫布前先查，暖路徑不碰 Agg。
    """
    if not card or card.get("error"):
        return ""
    memo_key = (
        "card",
        _lookup_card_fingerprint(card),
        int(CARD_PNG_DPI),
        int(LOOKUP_JPEG_QUALITY),
    )
    hit = _lookup_render_memo_get(memo_key, save_path)
    if hit:
        return hit
    try:
        attach_etf_price_nav(card)
    except Exception:
        pass
    os.makedirs(os.path.dirname(save_path) or ".", exist_ok=True)
    table = card["table"]
    n = max(len(table), 1)
    extra_lows = []
    for lab, px, dist in horizon_low_cells(card):
        # 有數字就畫第二排（horizon_low_cells 註解）；不准用「離低 ≤5%」把 240 低藏掉。
        # 短史塌窗時使用者要一眼看出長窗；長史時 240 低與 10 低不同也要看得到。
        extra_lows.append((lab, px, dist))
    low_rows = 2 if extra_lows else 1
    C = dict(_CARD)
    C.update({
        "page": "#0F172A",
        "panel": "#1E293B",
        "line": "#334155",
        "shadow": "#0B1220",
        "ink": "#F8FAFC",
        "ink_soft": "#CBD5E1",
        "ink_mute": "#94A3B8",
        "navy": "#1E293B",
        "hi_ink": "#FF7A85",
        "lo_ink": "#4ADE80",
        "up": "#FF7A85",
        "down": "#4ADE80",
        "hi_line": "#FF7A85",
        "lo_line": "#4ADE80",
        "hi_fill": "#3F1D2E",
        "lo_fill": "#063E34",
        "lo_hit_fill": "#063E34",
        "lo_hit_line": "#4ADE80",
        "tbl_line": "#334155",
    })

    # 每個區塊先算高度再由上往下堆。滿 20 列的溫度表收成 900×1560，對齊基本面直立卡。
    if n >= 20:
        pad_x = 2.2
        m_top, m_bot = 0.42, 0.36
    else:
        pad_x = 2.6
        m_top, m_bot = 1.0, 1.35
    from decision_card_signals import format_card_query_stamp

    date_line = str(card.get("query_date") or "")
    clock_line = str(card.get("query_clock") or "")
    if not date_line or not clock_line:
        date_line, clock_line = format_card_query_stamp(
            is_live=bool(card.get("is_live")),
            latest_date=card.get("latest_date"),
            generated_at=card.get("generated_at"),
            emerging=_card_is_emerging(card),
            quote_source=str(card.get("quote_source") or ""),
            listing=str(card.get("listing") or ""),
            stock_id=str(card.get("stock_id") or ""),
        )
    if n >= 20:
        head_h = 12.0
        title_band, box_h, box_gap, pane_pad = 2.7, 5.8, 0.75, 0.42
        tbl_title_h, hdr_h, body_h = 2.5, 2.4, 3.3
        gap = 0.55
    else:
        head_h = 5.7
        title_band, box_h, box_gap, pane_pad = 3.4, 7.4, 0.95, 1.05
        tbl_title_h, hdr_h, body_h = 3.5, 3.15, 5.05
        gap = 1.5
    badge_h, badge_gap = 3.05, 0.95
    sell_sub = ""
    try:
        from sell_discipline import apply_face_stance, sell_note_short

        apply_face_stance(card)
        sell_sub = sell_note_short(card)
    except Exception:
        sell_sub = ""
    try:
        from hold_prior_wave import attach_buy_verdict

        attach_buy_verdict(card)
    except Exception:
        pass
    stance_txt_plan = str(card.get("stance") or "今天先看表，先等")
    stance_note = _face_stance_note(card, sell_sub)
    stance_plan = _stance_pane_plan(
        stance_txt_plan,
        stance_note,
        lambda t, fs, weight=900: _text_w(t, fs, CARD_FIG_W, weight),
        pad_x,
        CARD_FIG_W,
    )
    stance_h = float(stance_plan["h"])

    fig_w = CARD_FIG_W
    badges = _trim_lookup_badges(
        list(card.get("badges") or []),
        str(card.get("monthly_stage") or ""),
    )
    badges = [
        "長線多頭" if b == "多頭格局" else "長線空頭" if b == "空頭格局" else b
        for b in badges
    ]
    badge_w = [_text_w(b, 10.4, fig_w, 900) + 3.4 for b in badges]
    badge_rows = _pack_badge_rows(list(zip(badges, badge_w)))
    try:
        from broker_points import visible_main_cost

        mc_val = visible_main_cost(card.get("main_cost"))
    except Exception:
        mc_val = None
    # 有分點平均買超才加一行；沒有真數就不畫、不加高度。
    mc_line_h = 2.45 if mc_val is not None else 0.0
    price_h = (
        8.2 + len(badge_rows) * badge_h + (len(badge_rows) - 1) * badge_gap
        + mc_line_h + _ohlc_nav_extra_h(card)
    )
    hi_pane_h = title_band + pane_pad + box_h + pane_pad
    lo_pane_h = title_band + pane_pad + low_rows * box_h + (low_rows - 1) * box_gap + pane_pad
    H = (
        m_top + head_h + gap + price_h + gap + stance_h + gap + hi_pane_h + gap + lo_pane_h
        + gap + tbl_title_h + hdr_h + n * body_h + m_bot
    )
    if n >= 20:
        target_h = float(fig_w) * (1920.0 / 1080.0) / 0.076
        base_h = H - n * body_h
        body_h = max(2.55, (target_h - base_h) / max(n, 1))
        H = base_h + n * body_h
    fig = _new_lookup_figure((fig_w, H * 0.076), CARD_PNG_DPI, C["page"])
    ax = fig.add_subplot(111)
    ax.set_xlim(0, 100)
    ax.set_ylim(0, H)
    ax.axis("off")
    fig.subplots_adjust(left=0.026, right=0.974, top=0.99, bottom=0.012)

    def tw(text, fs):
        return _text_w(text, fs, fig_w, 900)

    def pane(x, y, w, h, ec=C["line"], fc=C["panel"], r=0.9):
        ax.add_patch(patches.FancyBboxPatch(
            (x + 0.32, y - 0.40), w, h, boxstyle=f"round,pad=0,rounding_size={r}",
            facecolor=C["shadow"], edgecolor="none", zorder=1))
        ax.add_patch(patches.FancyBboxPatch(
            (x, y), w, h, boxstyle=f"round,pad=0,rounding_size={r}",
            facecolor=fc, edgecolor=ec, linewidth=1.1, zorder=2))

    def sec_title(x, cy, text, ink, sub=""):
        ax.add_patch(patches.FancyBboxPatch(
            (x, cy - 1.2), 0.9, 2.4, boxstyle="round,pad=0,rounding_size=0.42",
            facecolor=ink, edgecolor="none", zorder=3))
        ax.text(x + 2.1, cy, text, fontproperties=_fp(13.5, "bold"), color=ink, va="center", zorder=3)
        if sub:
            ax.text(x + 2.1 + tw(text, 13.5) + 1.9, cy, sub, fontproperties=_fp(9.6),
                    color=C["ink_soft"], va="center", zorder=3)

    inner_x = pad_x + 2.2
    box_gap_x = 1.7
    box_w = (100 - 2 * inner_x - 2 * box_gap_x) / 3.0

    def metric_box(x, y, lab, px, dist, *, high, hit=False):
        # 一格左右齊線才俐落：左標籤細字、右兩行價格＋％，不要上下疊三行、不要兩團置中。
        fc, ec = C["panel"], C["line"]
        try:
            dlt = float(dist) if dist is not None else None
        except (TypeError, ValueError):
            dlt = None
        if high:
            lc = C["hi_ink"]
            if dlt is not None and dlt >= -1.5:
                fc, ec = C["hi_fill"], C["hi_line"]
        elif hit or (dlt is not None and dlt <= 0.35):
            lc = C["lo_ink"]
            if dlt is not None and dlt <= 0.35:
                fc, ec = C["lo_fill"], C["lo_line"]
        else:
            lc = C["lo_ink"]
        d = _fmt_dist(dist)
        if high:
            dc = C["down"] if (dist is not None and float(dist) < 0) else C["up"]
        else:
            dc = C["up"]
        _paint_lr_box(
            ax, x, y, box_w, box_h, lab, _fmt_price(px),
            f"({d})" if d != "—" else d,
            lab_c=lc, prim_c=C["ink"], sec_c=dc, fc=fc, ec=ec,
        )

    # 標題：左代號股名，右只放當下日期時間。標語不要。
    y = H - m_top - head_h
    ax.add_patch(patches.FancyBboxPatch(
        (pad_x, y), 100 - 2 * pad_x, head_h, boxstyle="round,pad=0,rounding_size=0.85",
        facecolor=C["navy"], edgecolor=C["line"], linewidth=1.0, zorder=2))
    code = str(card["stock_id"])
    name = str(card.get("stock_name") or "")
    # 代號／股名固定白字；漲跌色只畫在收盤價，不要把股名染紅。
    # 溫度表是 220dpi 高卡。32／14pt 會讓副標與漲跌同一行互壓，改成這張卡塞得下的最大字級。
    name_fs = 22 if n >= 20 else 18
    name2_fs = 22 if n >= 20 else 16
    badge_fs = 13 if n >= 20 else 12.5
    sub_fs = 10 if n >= 20 else 8.4
    title_cy = y + head_h * (0.78 if n >= 20 else 0.68)
    ax.text(pad_x + 2.6, title_cy, code,
            fontproperties=_fp(name_fs, "bold"), color="#F8FAFC", va="center", zorder=3)
    name_x = pad_x + 2.6 + tw(code, name_fs) + 1.4
    ax.text(name_x, title_cy, name,
            fontproperties=_fp(name2_fs, "bold"), color="#F8FAFC", va="center", zorder=3)
    try:
        from industry_fine import extra_tags_for

        _theme = "／".join(extra_tags_for(code)[:2])
    except Exception:
        _theme = ""
    brand_x = 100 - pad_x - 2.6
    stamp = f"{date_line}  {clock_line}".strip() if clock_line else (date_line or _fmt_md(card.get("latest_date")))
    cursor = name_x + tw(name, name2_fs) + (4.2 if n >= 20 else 1.8)
    if _theme:
        badge = "★" + _theme
        ax.text(
            cursor, title_cy, badge,
            fontproperties=_fp(badge_fs, "bold"), color="#0F172A", va="center", zorder=4,
            bbox=dict(boxstyle="round,pad=0.28", facecolor="#FBBF24", edgecolor="#FBBF24", pad=0.15),
        )
        cursor += tw(badge, badge_fs) + 1.2
    right_limit = brand_x - tw(stamp, 11.2) - 3.4
    listing, industry, etf_kind = _title_listing_and_industry(card)
    fine = ""
    try:
        from industry_fine import load_cached_fine_industry

        _dbp = str(card.get("db_path") or os.environ.get("WAYNE_DB_PATH") or "")
        fine = str((load_cached_fine_industry(
            _dbp, [code], max_age_days=3650
        ).get(code) or {}).get("finest") or "")
    except Exception:
        fine = ""
    official = ""
    try:
        _dbp2 = str(card.get("db_path") or os.environ.get("WAYNE_DB_PATH") or "")
        if _dbp2:
            import sqlite3 as _sql2
            _cc = _sql2.connect(_dbp2, timeout=4)
            try:
                _rr = _cc.execute(
                    "SELECT industry FROM stock_universe WHERE stock_id=?", (code,)
                ).fetchone()
            finally:
                _cc.close()
            if _rr:
                official = str(_rr[0] or "").strip()
    except Exception:
        official = ""
    sub = "｜".join(x for x in (listing, official or industry, fine, "溫度表") if x)
    try:
        from industry_fine import resolve_unified_industry_identity, unified_industry_header

        ident = resolve_unified_industry_identity(
            str(card.get("db_path") or ""),
            str(card.get("stock_id") or ""),
            str(card.get("quote_source") or ""),
        )
        face = unified_industry_header(ident)
        if face:
            sub = f"{face}｜溫度表"
    except Exception:
        pass
    ax.text(
        pad_x + 2.6, y + head_h * (0.16 if n >= 20 else 0.24), sub,
        fontproperties=_fp(sub_fs, "bold"), color="#CBD5E1", va="center", zorder=3,
    )
    event = _title_event_text(card)
    news = str(card.get("news_label") or "").strip()
    if not news:
        from money_flow import industry_flow_tag

        news = industry_flow_tag(card.get("industry_flow") or "")
        if news == "資金流入":
            news = "族群流入"
        elif news == "資金流出":
            news = "族群流出"
    kind_lead = "" if (etf_kind and etf_kind in name) else etf_kind
    lead = "　".join(x for x in (listing, kind_lead) if x)
    if n < 20:
        for text, fs, color in fit_title_bar_extras(
            industry, event, right_limit - cursor, tw, news=news, lead=lead
        ):
            ax.text(cursor, title_cy, text, fontproperties=_fp(fs),
                    color=color, va="center", zorder=3)
            cursor += tw(text, fs) + 1.8
    header_top, header_h = y, head_h
    if n < 20:
        _paint_title_stamp(
            ax, tw, C, brand_x, title_cy, stamp, clock_line, _card_ohlc_tuple(card)
        )

    # 左：今開高低／昨收＋徽章；右：現價或收盤，不要跟左邊搶。
    y -= gap + price_h
    pane(pad_x, y, 100 - 2 * pad_x, price_h)
    chg = float(card.get("change_pct") or 0)
    chg_c = _close_chg_color(chg, C)
    prev_c = float(card.get("prev_close") or 0)
    chg_amt = (float(card["close"]) - prev_c) if prev_c else None
    px_right = 100 - pad_x - 3.2
    close_s = _fmt_price(card["close"])
    chg_bits = _close_move_bits(chg, chg_amt)
    if n < 20:
        _paint_close_right(ax, tw, C, px_right, y, price_h, close_s, chg_c, chg_bits, card)
    else:
        px_col = "#FF5C6C" if chg >= 0 else "#22E584"
        arrow = "▲" if chg > 0 else "▼" if chg < 0 else "－"
        amt = f"{abs(chg_amt):.2f}" if chg_amt is not None else ""
        move = f"{arrow} {amt} ({chg:+.2f}%) ｜ {stamp}".strip()
        if prev_c:
            move = "較昨日　" + move
        px_x = 100 - pad_x - 2.2
        ohlc = _card_ohlc_tuple(card)
        if ohlc:
            o, hi, lo, c = (float(ohlc[0]), float(ohlc[1]), float(ohlc[2]), float(ohlc[3]))
            span_k = max(hi - lo, 1e-6)
            candle_h = header_h * 0.36
            candle_cy = header_top + header_h * 0.78
            candle_x = px_x - tw(close_s, 22) - 2.6

            def _ky(p, _lo=lo, _sp=span_k, _cy=candle_cy, _h=candle_h):
                return _cy - _h / 2.0 + (float(p) - _lo) / _sp * _h

            ax.plot(
                [candle_x, candle_x], [_ky(lo), _ky(hi)],
                color=px_col, lw=1.15, solid_capstyle="round", zorder=6, clip_on=False,
            )
            body_top, body_bot = max(_ky(o), _ky(c)), min(_ky(o), _ky(c))
            ax.add_patch(patches.Rectangle(
                (candle_x - 0.45, body_bot), 0.9, max(body_top - body_bot, candle_h * 0.14),
                facecolor=px_col, edgecolor=px_col, zorder=6, clip_on=False,
            ))
            ax.text(
                candle_x - 0.7, candle_cy, "今K",
                ha="right", va="center", fontproperties=_fp(8, "bold"),
                color="#CBD5E1", zorder=6, clip_on=False,
            )
        else:
            ax.text(
                px_x - tw(close_s, 22) - 1.0, header_top + header_h * 0.78, "今K",
                ha="right", va="center", fontproperties=_fp(8, "bold"),
                color="#CBD5E1", zorder=6, clip_on=False,
            )
        price_lab = session_price_label(card)
        lab_x = px_x - tw(close_s, 22) - 0.7
        ax.text(
            lab_x, header_top + header_h * 0.78, price_lab,
            ha="right", va="center", fontproperties=_fp(11, "bold"), color="#E2E8F0", zorder=5,
        )
        ax.text(
            px_x, header_top + header_h * 0.78, close_s,
            ha="right", va="center", fontproperties=_fp(22, "bold"), color=px_col, zorder=5,
        )
        ax.text(
            100 - pad_x - 2.2, header_top + header_h * 0.16, move,
            ha="right", va="center", fontproperties=_fp(8.5, "bold"), color=px_col, zorder=5,
        )
    _paint_price_left(ax, tw, C, pad_x + 3.2, y, price_h, card, None, prev_c, mc_val)
    for row_i, brow in enumerate(badge_rows):
        by = _price_badge_row_y(y, row_i, badge_h, badge_gap)
        bx = pad_x + 3.2
        for btxt, bw in brow:
            show = btxt
            if btxt == "多頭格局":
                show = "長線多頭"
            elif btxt == "空頭格局":
                show = "長線空頭"
            b_bg, b_fg = _badge_style(btxt)
            # 白底黑字膠囊改深石板，避免上半部三顆白塊。
            if str(b_bg).lower() in ("#ffffff", "#fff", "white") or str(b_fg).lower() in ("#111111", "#000000", "#111827"):
                b_bg, b_fg = "#1E293B", "#F8FAFC"
            edge = "#334155"
            ax.add_patch(patches.FancyBboxPatch(
                (bx, by), bw, badge_h, boxstyle="round,pad=0,rounding_size=0.55",
                facecolor=b_bg, edgecolor=edge,
                linewidth=0.9, zorder=3))
            ax.text(bx + bw / 2, by + badge_h / 2, show, fontproperties=_fp(10.2, "bold"),
                    color=b_fg, ha="center", va="center", zorder=4)
            bx += bw + 1.7

    # 左：今日態度＋白話標題；作者提醒當下整塊打底，金句再墊一層，避免看漏。
    y -= gap + stance_h
    kind = str(card.get("stance_kind") or "wait")
    stance_txt = str(card.get("stance") or "今天先看表，先等")
    hl_kind = ""
    try:
        from sell_discipline import sell_highlight_kind

        hl_kind = sell_highlight_kind(card)
    except Exception:
        hl_kind = ""
    def _calm_stance(text: str) -> str:
        from market_face import SHORT_RISK_LINE

        s = str(text or "")
        line = SHORT_RISK_LINE
        s = s.replace("這波先當結束。", line + "。")
        return s.replace("這波先當結束", line)

    stance_txt = _calm_stance(stance_txt)
    risk_line_on = False
    try:
        from market_face import SHORT_RISK_LINE, risk_gate_active

        if table is not None and len(table) >= 2:
            c0 = float(table.iloc[0]["close"])
            c1 = float(table.iloc[1]["close"])
            if c1 and risk_gate_active((c0 - c1) / c1 * 100.0):
                stance_txt = SHORT_RISK_LINE
                risk_line_on = True
    except Exception:
        risk_line_on = False
    # 深石板卡片＋左側琥珀條。不再用粉紅底。
    s_fc, s_ec, s_ink = "#1E293B", "#FBBF24", "#F8FAFC"
    pane_fc = "#1E293B"
    pane(pad_x, y, 100 - 2 * pad_x, stance_h, ec="#334155", fc=pane_fc)
    ax.add_patch(patches.Rectangle(
        (pad_x, y), 0.55, stance_h, facecolor="#FBBF24", edgecolor="none", zorder=4))
    chip_w = float(stance_plan["chip_w"])
    chip_h = 2.15
    chip_y = y + stance_h - chip_h - 0.55
    ax.add_patch(patches.FancyBboxPatch(
        (pad_x + 3.0, chip_y), chip_w, chip_h,
        boxstyle="round,pad=0,rounding_size=0.45",
        facecolor=s_fc, edgecolor=s_ec, linewidth=0.8, zorder=4))
    ax.text(pad_x + 3.0 + chip_w / 2, chip_y + chip_h / 2, "今日態度",
            fontproperties=_fp(11.0, "bold"), color=s_ink, ha="center", va="center", zorder=5)
    title_x = float(stance_plan["title_x"])
    title_fs = float(stance_plan["title_fs"])
    ax.text(title_x, chip_y + chip_h / 2, stance_txt,
            fontproperties=_fp(title_fs, "bold"), color=s_ink, va="center", zorder=4)
    same_row = "" if risk_line_on else _calm_stance(stance_plan.get("same_row") or "")
    note_ink = C["cut_fill"] if hl_kind == "cut" else ("#FDE047" if hl_kind else "#CBD5E1")
    note_wash = ""
    if same_row:
        note_x = title_x + tw(stance_txt, title_fs) + 2.4
        if note_wash:
            nw = tw(same_row, 11.2) + 2.4
            ax.add_patch(patches.FancyBboxPatch(
                (note_x - 1.1, chip_y + chip_h / 2 - 1.15), nw, 2.3,
                boxstyle="round,pad=0,rounding_size=0.4",
                facecolor=note_wash, edgecolor="none", zorder=4))
        ax.text(note_x, chip_y + chip_h / 2, same_row,
                fontproperties=_fp(11.2, "bold") if hl_kind else _fp(11.2),
                color=note_ink, ha="left", va="center", zorder=5)
    below = [] if risk_line_on else [_calm_stance(ln) for ln in list(stance_plan.get("below") or [])]
    note_dy = float(stance_plan.get("note_dy") or _STANCE_NOTE_STACK)
    ny = y + 1.50 + note_dy * max(0, len(below) - 1)
    for ln in below:
        if note_wash:
            nw = min(tw(ln, 11.2) + 2.8, 100 - 2 * pad_x - 4.2)
            ax.add_patch(patches.FancyBboxPatch(
                (pad_x + 2.4, ny - 1.20), nw, 2.45,
                boxstyle="round,pad=0,rounding_size=0.4",
                facecolor=note_wash, edgecolor="none", zorder=4))
        ax.text(pad_x + 3.2, ny, ln,
                fontproperties=_fp(11.2, "bold") if hl_kind else _fp(11.2),
                color=note_ink, va="center", zorder=5)
        ny -= note_dy

    # 高點
    y -= gap + hi_pane_h
    pane(pad_x, y, 100 - 2 * pad_x, hi_pane_h, ec=C["hi_line"])
    sec_title(pad_x + 2.6, y + hi_pane_h - title_band / 2, "高點資訊（收盤價）", C["hi_ink"],
              f"10日／20日／60日　季線斜率 {card.get('ma60s')}　季均量 {int(card.get('qty60') or 0):,}")
    highs = [("10日高(收盤)", card["h10"], card["dist_h10"]),
             ("20日高(收盤)", card["h20"], card["dist_h20"]),
             ("60日高(收盤)", card["h60"], card["dist_h60"])]
    for i, (lab, px, dist) in enumerate(highs):
        metric_box(inner_x + i * (box_w + box_gap_x), y + pane_pad, lab, px, dist, high=True)

    # 低點：短中期一排，120／240／480 另一排。
    y -= gap + lo_pane_h
    pane(pad_x, y, 100 - 2 * pad_x, lo_pane_h, ec=C["lo_line"])
    sec_title(pad_x + 2.6, y + lo_pane_h - title_band / 2, "低點資訊（收盤價）", C["lo_ink"],
              f"20日（高低操作空間 {card['space_20']}%）／60日（高低操作空間 {card['space_60']}%）")
    lows = [("10日低(收盤)", card["l10"], card["dist_l10"]),
            ("20日低(收盤)", card["l20"], card["dist_l20"]),
            ("60日低(收盤)", card["l60"], card["dist_l60"])]
    row1_y = y + pane_pad + ((box_h + box_gap) if extra_lows else 0)
    for i, (lab, px, dist) in enumerate(lows):
        hit = dist is not None and float(dist) <= 2.0
        metric_box(inner_x + i * (box_w + box_gap_x), row1_y, lab, px, dist, high=False, hit=hit)
    if extra_lows:
        for i, (lab, px, dist) in enumerate(extra_lows[:3]):
            hit = dist is not None and float(dist) <= 2.0
            metric_box(inner_x + i * (box_w + box_gap_x), y + pane_pad,
                       f"{lab[:-1]}日低點", px, dist, high=False, hit=hit)

    # 過去 20 天：欄序跟作者卡同一套（預警→升降→溫度計）。升降＝溫度趨勢，不是股價漲跌。
    # 有色＝整格洗底＋字置中；不准半高 pill／方塊露白（見 docs 視覺準則）。
    y -= gap + tbl_title_h
    span = 100 - 2 * pad_x
    ax.add_patch(patches.Rectangle(
        (pad_x, y), span, tbl_title_h,
        facecolor="#0F172A", edgecolor="none", lw=0, zorder=2,
    ))
    ax.text(pad_x + 1.4, y + tbl_title_h / 2, "過去 20 天記錄",
            fontproperties=_fp(13.5, "bold"), color="#F8FAFC", va="center", zorder=3)
    ax.text(pad_x + 28.0, y + tbl_title_h / 2,
            "預警會露出 20高／10低；升降＝溫度升降（不是股價）；最右欄＝480日量",
            fontproperties=_fp(9.2), color="#CBD5E1", va="center", zorder=3)
    headers = ["日期", "收盤價", "漲跌%", "獲利", "預警", "升降", "溫度計", "月乖離", "120日量", "480日量"]
    # 收盤加寬（萬元股）。月乖離留著。漲跌／480 是補上的欄，不拿掉既有欄。
    weights = [10.4, 8.4, 9.8, 9.2, 8.8, 13.6, 9.6, 7.8, 11.2, 11.2]
    wash_signal_cols = {3, 4, 5, 6}  # 獲利／預警／升降／溫度：柔光膠囊，底用斑馬紋
    xs = [pad_x]
    for wgt in weights:
        xs.append(xs[-1] + span * wgt / sum(weights))
    tbl_top = y
    for i, h in enumerate(headers):
        ax.add_patch(patches.Rectangle((xs[i], tbl_top - hdr_h), xs[i + 1] - xs[i], hdr_h,
                                       facecolor="#1E293B", edgecolor="#334155", lw=0.7, zorder=2))
        ax.text((xs[i] + xs[i + 1]) / 2, tbl_top - hdr_h / 2, h, fontproperties=_fp(10.4, "bold"),
                ha="center", va="center", color="#F8FAFC", zorder=3)
    ry = tbl_top - hdr_h
    from decision_card_signals import display_alert_cell
    peak_close = None
    try:
        peak_close = float(pd.to_numeric(table["close"], errors="coerce").max())
    except Exception:
        peak_close = None
    _ = profit_cell_style, vol_rank_cell_style, temp_cell_style

    for row_i, (_, r) in enumerate(table.iterrows()):
        y1 = ry - body_h
        bias = float(r.get("bias_monthly") or 0)
        date_live = table_row_is_live(card, r["date"])
        rank = int(r.get("vol_rank_120") or 99)
        temp_n = float(r.get("temp_num") or 0) or _parse_temp_n(r.get("溫度計"))
        trend = str(r.get("升降") or "No")
        if is_blank_card_signal(trend):
            trend = "No"
        trend_note = str(r.get("升降註") or "")
        hl = str(r["高低"])
        al = display_alert_cell(str(r["預警"]), hl)
        if is_blank_card_signal(al):
            al = "No"
        base = C["white"]
        nxt = table.iloc[row_i + 1] if row_i + 1 < len(table) else None
        nxt_close = None
        if nxt is not None:
            try:
                nxt_close = float(nxt["close"])
            except (TypeError, ValueError, KeyError):
                nxt_close = None
        limit_chip = quote_limit_chip_colors(
            quote_limit_side(r["close"], nxt_close, emerging=_card_is_emerging(card)), C
        )
        p_bg, p_fg = _profit_heat_draw(_row_profit(r), _row_profit(nxt), base)
        # 股價格：只有真漲停／跌停整格；其餘白底（最高溫／最高價不准染）
        px_bg, px_fg = (limit_chip if limit_chip else price_cell_style(hl, base, al))
        al_bg, al_fg = alert_cell_style(al, base)
        tbg, tfg = _temp_heat_draw(temp_n, base)
        tr_bg, tr_fg = temp_trend_cell_style(trend, base)
        vbg, vfg = _vol_heat_draw(rank, base)
        b_bg, b_fg = bias_cell_style(bias, base)
        # 最高溫：洗其他欄；股價格維持白底（除非上面已是漲跌停）
        row_peak = trend == "最高溫"
        peak_wash = C["pill_hi"]
        if row_peak:
            p_bg, p_fg = peak_wash, C["white"]
            al_bg, al_fg = peak_wash, C["white"]
            tbg, tfg = peak_wash, C["white"]
            tr_bg, tr_fg = peak_wash, C["white"]
            b_bg, b_fg = peak_wash, C["white"]
            if vbg not in (C["white"], C["panel"], C["neutral_bg"]):
                vbg, vfg = peak_wash, C["white"]
        fills = [base, px_bg, p_bg, al_bg, tr_bg, tbg, b_bg, vbg]
        fgs = [C["ink_soft"], px_fg, C["ink"], p_fg, al_fg, tr_fg, tfg, b_fg, vfg, vfg]
        chg_txt = "—"
        try:
            if nxt_close not in (None, 0) and float(nxt_close) != 0:
                chg_txt = f"{(float(r['close']) / float(nxt_close) - 1.0) * 100:+.1f}%"
        except (TypeError, ValueError, ZeroDivisionError):
            chg_txt = "—"
        v480 = r.get("vol_rank_480") if hasattr(r, "get") else None
        try:
            v480_txt = "—" if v480 is None or v480 == "" else f"第{int(float(v480))}名"
        except (TypeError, ValueError):
            v480_txt = str(v480 or "—")
        draw = str(r["date"] or "")
        if len(draw) == 8 and draw.isdigit():
            date_lab = f"{int(draw[4:6])}/{int(draw[6:8])}"
        else:
            date_lab = _fmt_md_tpl(r["date"])
        try:
            if float(r["close"]) == peak_close:
                date_lab = "★" + date_lab
        except (TypeError, ValueError):
            pass
        vals = [
            date_lab,
            _fmt_price(r["close"]),
            chg_txt,
            str(r["獲利"]).replace("+", ""),
            al,
            trend,
            str(r["溫度計"]),
            str(r["月乖離"]).replace("+", ""),
            str(r["120日量"]),
            v480_txt,
        ]
        dual_trend = bool(trend_note) and not is_blank_card_signal(trend)
        whites = (C["white"], C["panel"], C["neutral_bg"])
        zebra = "#1E293B" if (row_i % 2 == 0) else "#172033"
        for i, val in enumerate(vals):
            col_w = xs[i + 1] - xs[i]
            wash = C["white"]
            if i == 0:
                wash = C["white"]
            elif i == 1:
                # 收盤：漲跌停才上膠囊，其餘斑馬底
                wash = px_bg if limit_chip else C["white"]
            elif row_peak:
                wash = peak_wash
            elif i == 3 and p_bg not in whites:
                wash = p_bg
            elif i in (4, 5, 6) and fills[i - 1] not in whites and not is_blank_card_signal(val):
                wash = fills[i - 1]
            elif i == 7 and bias > 0:
                # 月乖離正值：粉紅連續漸層；負值仍白底綠字
                b_heat, b_ink = _heat_pair(
                    bias,
                    (
                        (0.0, "#FFEBEE", C["up"]),
                        (8.0, "#FFCDD2", C["up"]),
                        (16.0, "#F8BBD0", C["up"]),
                        (24.0, "#F48FB1", C["up"]),
                        (32.0, "#EC407A", C["white"]),
                        (45.0, C["pill_hi"], C["white"]),
                    ),
                )
                if b_heat not in whites:
                    wash = b_heat
                    fgs[7] = b_ink
            elif i == 8 and vbg not in whites:
                wash = vbg
            if i >= 3 and wash == C["white"]:
                wash = zebra
            _cell_wash(ax, xs[i], y1, col_w, body_h, zebra, C["line"])
            cap_bg, cap_ink = _soft_capsule(wash)
            if wash not in whites:
                cap_x = col_w * 0.14
                cap_y = body_h * 0.22
                ax.add_patch(patches.FancyBboxPatch(
                    (xs[i] + cap_x, y1 + cap_y),
                    max(col_w - 2 * cap_x, 0.3),
                    max(body_h - 2 * cap_y, 0.3),
                    boxstyle="round,pad=0.15",
                    facecolor=cap_bg,
                    edgecolor="none",
                    lw=0,
                    zorder=2.6,
                ))
            cx, cy = (xs[i] + xs[i + 1]) / 2, (ry + y1) / 2
            if i == 0 and date_live:
                ink = cell_ink_on_wash(zebra, fgs[i])
                ax.text(cx, cy + 0.78, val, fontproperties=_fp(10.5),
                        ha="center", va="center", color=ink, zorder=3)
                ax.text(cx, cy - 0.98, "盤中", fontproperties=_fp(9.0, "bold"),
                        ha="center", va="center", color=C["pill_hi"], zorder=3)
                continue
            if i == 4:
                alab = str(val)
                if is_blank_card_signal(val) or alab in ("No", "—", ""):
                    aink, alab = "#64748B", "No"
                elif "最高價" in alab:
                    aink = "#FDE047"
                elif "低" in alab:
                    aink = "#4ADE80"
                elif "高" in alab:
                    aink = "#FF7A85"
                else:
                    aink = "#F8FAFC"
                ax.text(cx, cy, alab, fontproperties=_fp(10.0, "bold"),
                        ha="center", va="center", color=aink, zorder=3)
                continue
            if (
                i == 5
                and dual_trend
                and not row_peak
                and "背離" not in str(trend_note or "")
                and "背離" not in str(trend or "")
            ):
                note = _trend_note_short(trend_note)
                nbg, nfg = temp_trend_note_cell_style(trend_note, base)
                main_lab = "壓縮" if trend == "溫度壓縮" else trend
                halves = dual_trend_half_boxes(xs[i], y1, col_w, body_h)
                sbg, sfg = _soft_capsule(tr_bg)
                nbg2, nfg2 = _soft_capsule(nbg)
                _draw_trend_half(
                    ax, halves["main_box"], halves["main_xy"],
                    main_lab, sbg, sfg, halves["main_fs"],
                )
                _draw_trend_half(
                    ax, halves["note_box"], halves["note_xy"],
                    note, nbg2, nfg2, halves["note_fs"],
                )
                ax.add_patch(patches.Rectangle(
                    (xs[i], y1), col_w, body_h, facecolor="none",
                    edgecolor=C["tbl_line"], lw=0.7, zorder=4,
                ))
                continue
            if i == 5:
                lab = str(val)
                note = str(trend_note or "")
                if "背離" in note and "背離" not in lab:
                    lab = f"{lab}背離"
                if "背離" in lab or "背離" in note:
                    lab = "⚠" + lab
                    ink5 = "#FDE047"
                elif "最高溫" in lab:
                    ink5 = "#FDE047"
                elif "升" in lab:
                    ink5 = "#FF7A85"
                elif "降" in lab:
                    ink5 = "#4ADE80"
                else:
                    ink5 = "#F8FAFC"
                ax.text(cx, cy, lab, fontproperties=_fp(10.0, "bold"),
                        ha="center", va="center", color=ink5, zorder=3)
                continue
            if i in wash_signal_cols and is_blank_card_signal(val):
                ax.text(cx, cy, "No",
                        fontproperties=_fp(11), color=C["ink_mute"], ha="center", va="center", zorder=3)
                continue
            px_fs = 9.0 if (i == 1 and len(str(val)) >= 7) else (9.6 if i in wash_signal_cols else 10.0)
            # 股價格：漲跌停白字、其餘深字；其他欄深底白／淺底深
            if i == 2 and str(val).startswith("-"):
                ink = "#4ADE80"
            elif i == 2 and str(val).startswith("+"):
                ink = "#FF7A85"
            elif i == 2:
                ink = "#F8FAFC"
            elif i == 1 and limit_chip:
                ink = C["white"]
            elif i == 1:
                ink = "#F8FAFC"
            elif i in (6, 8, 9) and (
                (i == 6 and temp_n >= 80)
                or (i == 8 and rank == 1)
                or (i == 9 and str(val) == "第1名")
            ):
                ink = "#FDE047"
            else:
                if wash not in whites:
                    ink = cap_ink
                else:
                    ink_bg = zebra
                    ink = cell_ink_on_wash(ink_bg, fgs[i])
            weight = "bold" if i != 0 else "normal"
            ax.text(cx, cy, val, fontproperties=_fp(px_fs, weight),
                    ha="center", va="center", color=ink, zorder=3)
        ry = y1
    ax.add_patch(patches.Rectangle((pad_x, ry), span, tbl_top - ry, facecolor="none",
                                   edgecolor=C["tbl_line"], lw=1.1, zorder=4))

    # LAB-ONLY：高低卡文字／glyph 延伸（旗標預設關＝no-op；不准改 leave_zero）
    _maybe_lab_lookup_marks(ax, None, None, chart_kind="card", card=card)

    save_path = _savefig_lookup_png(fig, save_path, CARD_PNG_DPI)
    _close_lookup_figure(fig)
    if n >= 20:
        _fit_temperature_canvas(save_path)
    _lookup_render_memo_put(memo_key, save_path)
    return save_path

def _load_ohlc(stock_id: str, db_path: str = None, days: int = 180) -> pd.DataFrame:
    path = db_path or get_db_path()
    # 導航與決策卡同尺：庫內只到最後完整收；盤中未收／半套日不准當末日
    cap = ""
    try:
        from quote_integrity import db_as_of_trading_date

        cap = str(db_as_of_trading_date(path) or "").replace("-", "")[:8]
    except Exception:
        cap = ""
    conn = sqlite3.connect(path, timeout=30.0)
    conn.execute("PRAGMA busy_timeout=10000;")
    if len(cap) == 8:
        df = pd.read_sql_query(
            """
            SELECT date, stock_name, open, high, low, close, volume, pct_change
            FROM daily_quotes
            WHERE stock_id = ? AND replace(CAST(date AS TEXT), '-', '') <= ?
            ORDER BY date DESC LIMIT ?
            """,
            conn,
            params=(str(stock_id).strip(), cap, days),
        )
    else:
        df = pd.read_sql_query(
            """
            SELECT date, stock_name, open, high, low, close, volume, pct_change
            FROM daily_quotes WHERE stock_id = ? ORDER BY date DESC LIMIT ?
            """,
            conn,
            params=(str(stock_id).strip(), days),
        )
    conn.close()
    emerging = False
    if df.empty or len(df) < 5:
        try:
            from emerging_quotes import load_stock_bars

            em = load_stock_bars(path, stock_id, days)
        except Exception:
            em = None
        if em is not None and not em.empty:
            df = em
            emerging = True
    if df.empty:
        return df
    df = df.iloc[::-1].reset_index(drop=True)
    df["stock_id"] = str(stock_id).strip()
    if emerging:
        # 興櫃：截到官方可認日（盤中今日均價不當導航末日）
        if len(cap) == 8:
            dnorm = df["date"].astype(str).str.replace("-", "", regex=False)
            df = df[dnorm <= cap].reset_index(drop=True)
        return df
    try:
        from live_quote import append_live_bar

        df = append_live_bar(df, str(stock_id).strip())
    except Exception:
        pass
    return df


def generate_decision_card(stock_id: str, db_path: str = None, lookback: int = 20) -> str:
    sid = str(stock_id).strip()
    df = _load_ohlc(sid, db_path, 375)
    if df.empty or len(df) < 5:
        return f"⚠️ 找不到 <code>{html_escape(sid)}</code> 的日 K（請先完成歷史庫／盤後增量）。"
    engine = NavigatorEngine(db_path or get_db_path())
    card = engine.get_decision_card(sid, lookback=lookback)
    if "error" in card:
        return f"⚠️ {html_escape(card['error'])}"
    try:
        from broker_points import attach_main_cost

        attach_main_cost(card, db_path or get_db_path(), fetch=False)
    except Exception:
        pass
    name = card.get("stock_name") or str(df["stock_name"].iloc[-1] or sid)
    chg = float(card.get("change_pct") or 0)
    prev_c = float(card.get("prev_close") or 0)
    chg_amt = (float(card["close"]) - prev_c) if prev_c else None
    from stock_links import html_named, html_stock_anchor
    from tg_layout import format_move_plain, html_escape, html_face, kv_compact, kv_html_compact, section, join_sections
    from chip_tape import build_tape, fmt_lots

    tape = build_tape(db_path or get_db_path(), sid) or {}
    move = format_move_plain(chg_amt, chg)
    last = tape.get("last") or {}
    ohlc = ""
    if last:
        ohlc = f"{_fmt_price(last.get('open'))} / {_fmt_price(last.get('high'))} / {_fmt_price(last.get('low'))}"
    badge = "　".join(str(x) for x in (card.get("badges") or []) if x)
    try:
        head = html_stock_anchor(sid, name, db_path)
    except Exception:
        head = f"<b>{html_escape(sid)} {html_escape(name)}</b>"
        listing, industry, etf_kind = _title_listing_and_industry(card)
        if listing:
            head = f"{head}　{html_escape(listing)}"
        kind_lead = "" if (etf_kind and etf_kind in str(name)) else etf_kind
        extra = kind_lead or industry
        if extra and extra not in listing:
            head = f"{head}　{html_escape(extra)}"
    event = _title_event_text(card)
    if event:
        head = f"{head}　{html_escape(event)}"
    title_block = f"{head}\n{html_escape(badge)}" if badge else head
    chip_block = ""
    chip_lines = []
    tape_has_chips = bool((tape or {}).get("has_chips")) and not bool((tape or {}).get("emerging"))
    if tape_has_chips:
        def _chip_row(lab: str, key: str) -> str:
            blob = tape.get(key) or {}
            phrase = html_escape(str(blob.get("phrase") or ""))
            lots = html_face(fmt_lots(blob.get("net", 0)))
            right = f"{lots}　{phrase}".strip()
            return kv_html_compact(html_named(lab), right)

        chip_lines = [
            _chip_row("外資", "foreign"),
            _chip_row("投信", "trust"),
            _chip_row("自營", "dealer"),
            _chip_row("法人", "three"),
            kv_html_compact(
                "籌碼佔量",
                (
                    f"截至 {html_escape(tape.get('chip_asof_label'))}　"
                    if str(tape.get("chip_asof_label") or "").strip()
                    else ""
                )
                + html_face(f"{tape.get('inst_pct', 0):+.1f}%")
                + "（法人買賣超÷成交量）",
            ),
        ]
    try:
        from broker_points import visible_main_cost

        mc = visible_main_cost(card.get("main_cost"))
    except Exception:
        mc = None
    if mc is not None:
        chip_lines.append(kv_compact("主力成本", f"{float(mc):.2f}（分點平均買超）"))
    flow = str(card.get("industry_flow") or "").strip()
    if flow:
        chip_lines = [kv_compact("資金", flow.rstrip("。"))] + chip_lines
    if chip_lines:
        chip_block = section(*chip_lines)
    vol_line = (tape.get("volume") or {}).get("line") or "—"
    extra_flags = tape.get("conflict") or ""
    bias = card.get("bias_monthly")
    bias_s = f"{float(bias):+.1f}%" if bias is not None else "—"
    month_s = str(card.get("monthly_stage_short") or "").strip()
    from decision_card_signals import volume_headline_rank, volume_rank_pair_text

    vol_lab, vol_n = volume_headline_rank(
        card.get("vol_rank_480") or 99,
        card.get("vol_rank") or 99,
        card.get("vol_rank_60") or 99,
    )
    vol_pair = volume_rank_pair_text(
        card.get("vol_rank_480") or 99,
        card.get("vol_rank") or 99,
        card.get("vol_rank_60") or 99,
    )
    try:
        from fundamentals import glance_fundamentals_rows

        skip = ("資金", "同業法人") if flow else ()
        fund_block = section(
            *glance_fundamentals_rows(
                sid, db_path or get_db_path(), skip_labels=skip
            )
        )
    except Exception:
        fund_block = ""
    try:
        from sell_discipline import attach_sell

        attach_sell(card)
    except Exception:
        pass
    hold_lines = []
    try:
        from hold_prior_wave import hold_note_lines

        hold_lines = hold_note_lines(card)
    except Exception:
        hold_lines = []
    setup_block = section("<b>協助判斷</b>", *hold_lines) if hold_lines else ""
    tail = section(*[x for x in (extra_flags, fund_block) if x])
    try:
        from live_quote import live_clock_suffix

        date_note = live_clock_suffix(
            bool(card.get("is_live")),
            str(card.get("live_time") or ""),
            emerging=_card_is_emerging(card),
        )
    except Exception:
        date_note = " 盤中" + (f" {card.get('live_time')}" if card.get("live_time") else "") if card.get("is_live") else ""
    return join_sections(
        title_block,
        section(
            kv_compact("日期", _fmt_md(card["latest_date"]) + date_note),
            kv_compact("今開高低", ohlc or "—"),
            *([kv_compact("昨收", _fmt_price(prev_c))] if prev_c else []),
            kv_compact(session_price_label(card), f"{_fmt_price(card['close'])}　{('較昨日 ' + move) if prev_c else move}"),
            *[
                kv_compact(bit.split(" ", 1)[0], bit.split(" ", 1)[1])
                for bit in etf_nav_line_bits(card) if " " in bit
            ],
        ),
        section(
            kv_compact("距20日高", f"{card['dist_h20']:+.1f}%"),
            kv_compact("獲利", f"{card.get('gain_pct', card.get('dist_l60')):+.1f}%"),
            kv_compact("起算", f"近60個日曆天收盤低 {card.get('cal60_low', '—')}"),
            kv_compact("距60根低", f"{card.get('dist_l60'):+.1f}%"),
            *[
                kv_compact(f"距{lab}", _fmt_dist(dist))
                for lab, _px, dist in horizon_low_cells(card)
            ],
            kv_compact("月空間", f"{card['space_20']}%"),
            kv_compact("季空間", f"{card['space_60']}%"),
            kv_compact("月乖離", bias_s),
            *([kv_compact("月K", month_s)] if month_s else []),
        ),
        section(
            kv_compact("溫度", card.get("temp_c") or "—"),
            kv_compact("量排名", vol_pair),
            kv_compact("量比", vol_line),
        ),
        chip_block,
        setup_block,
        tail,
        sep="\n＝＝＝＝＝＝＝＝＝＝＝＝\n",
    )


def _paint_emerging_revenue_line(
    ax,
    pts: list,
    *,
    x0: float,
    y0: float,
    w: float,
    h: float,
    C: dict,
    tw,
) -> None:
    """
    興櫃月營收折線：佔原「空間／熱度」高度。
    質感＝淡底帶＋細格線＋面積＋白邊圓點；每月都標短數字（單位見標題），標在點上方不壓月份。
    """
    if not pts or w < 8 or h < 6:
        return
    # 內緣留白：左縱軸、下月份、上數值（數值永不踩月份列）
    pad_l, pad_r, pad_b, pad_t = 9.2, 2.4, 5.2, 4.2
    plot_l = x0 + pad_l
    plot_r = x0 + w - pad_r
    plot_b = y0 + pad_b
    plot_t = y0 + h - pad_t
    if plot_r - plot_l < 6 or plot_t - plot_b < 4:
        return
    revs_raw = [p.get("revenue") for p in pts]
    revs = [float(v) for v in revs_raw if v is not None]
    if not revs:
        # 全年尚無營收：只畫 1–12 月標
        month_y = y0 + 1.65
        n_p = len(pts)
        for i, p in enumerate(pts):
            if n_p == 1:
                px = (x0 + w) / 2
            else:
                px = (x0 + 9.2) + ((x0 + w - 2.4) - (x0 + 9.2)) * (i / (n_p - 1))
            ax.text(
                px, month_y, str(p.get("month_lab") or ""),
                fontproperties=_fp(9.6, "bold"), color=C["ink_mute"],
                ha="center", va="center", zorder=5,
            )
        return
    rmin, rmax = min(revs), max(revs)
    if rmax <= rmin:
        rmax = rmin + 1.0
    pad_rev = (rmax - rmin) * 0.12
    rlo = max(0.0, rmin - pad_rev) if rmin >= 0 else rmin - pad_rev
    rhi = rmax + pad_rev
    if rhi <= rlo:
        rhi = rlo + 1.0

    def _yi(v: float) -> str:
        try:
            from fundamentals import format_yi

            return format_yi(v)
        except Exception:
            return f"{v / 100000:.2f}億元" if abs(v) >= 100 else f"{v:.0f}"

    def _yi_short(v: float) -> str:
        return _yi(v).replace("億元", "").strip()

    # 畫面上下再各留一截，最低點不會貼月份、最高點不會貼頂
    y_span = plot_t - plot_b
    map_b = plot_b + y_span * 0.16
    map_t = plot_t - y_span * 0.10

    def _py(rv: float) -> float:
        return map_b + (map_t - map_b) * ((float(rv) - rlo) / (rhi - rlo))

    n_p = len(pts)
    xs: list = []
    for i in range(n_p):
        if n_p == 1:
            xs.append((plot_l + plot_r) / 2)
        else:
            xs.append(plot_l + (plot_r - plot_l) * (i / (n_p - 1)))

    ax.add_patch(
        patches.FancyBboxPatch(
            (x0 + 0.35, y0 + 0.25),
            w - 0.7,
            h - 0.5,
            boxstyle="round,pad=0,rounding_size=0.35",
            facecolor="#F7F9FC",
            edgecolor="none",
            zorder=2,
        )
    )
    mid_v = (rmin + rmax) / 2.0
    # 點上都有短數字時，軸只留中／高兩檔，避免最低點跟軸標黏在一起
    guide_vals = []
    for gv in (mid_v, rmax):
        if not guide_vals or abs(gv - guide_vals[-1]) > (rmax - rmin) * 0.08 + 1e-9:
            guide_vals.append(gv)
    for gv in guide_vals:
        gy = _py(gv)
        ax.plot(
            [plot_l, plot_r],
            [gy, gy],
            color="#E8ECF2",
            lw=0.75,
            solid_capstyle="round",
            zorder=3,
        )
        ax.text(
            plot_l - 0.55,
            gy,
            _yi_short(gv),
            fontproperties=_fp(9.0),
            color=C["ink_mute"],
            ha="right",
            va="center",
            zorder=4,
        )
    if rlo <= 0 <= rhi:
        ax.plot(
            [plot_l, plot_r],
            [_py(0.0), _py(0.0)],
            color="#D5DBE5",
            lw=1.05,
            solid_capstyle="round",
            zorder=3,
        )
    # 折線只連有數的點；空槽（9–12）佔位不連線、不造假
    seg_x, seg_y = [], []
    area_done = False
    for i, raw in enumerate(revs_raw):
        if raw is None:
            if len(seg_x) >= 2:
                if not area_done:
                    ax.fill(
                        [seg_x[0], *seg_x, seg_x[-1]],
                        [map_b, *seg_y, map_b],
                        facecolor="#1E293B",
                        edgecolor="none",
                        alpha=0.07,
                        zorder=3,
                        linewidth=0,
                    )
                    area_done = True
                ax.plot(
                    seg_x, seg_y, color=C["navy"], lw=2.35,
                    solid_capstyle="round", solid_joinstyle="round",
                    zorder=5, antialiased=True,
                )
            elif len(seg_x) == 1:
                pass
            seg_x, seg_y = [], []
            continue
        seg_x.append(xs[i])
        seg_y.append(_py(float(raw)))
    if len(seg_x) >= 2:
        ax.fill(
            [seg_x[0], *seg_x, seg_x[-1]],
            [map_b, *seg_y, map_b],
            facecolor="#1E293B",
            edgecolor="none",
            alpha=0.07,
            zorder=3,
            linewidth=0,
        )
        ax.plot(
            seg_x, seg_y, color=C["navy"], lw=2.35,
            solid_capstyle="round", solid_joinstyle="round",
            zorder=5, antialiased=True,
        )
    # 每月都標短數字（有數才標）；字級對齊高低卡副標 9.6；空槽淡月標
    month_y = y0 + 1.95
    label_floor = plot_b + 0.45
    for i, (px, raw) in enumerate(zip(xs, revs_raw)):
        mlab = str(pts[i].get("month_lab") or "")
        if raw is None:
            # 空槽：淡月標＋細虛點，宣告 9–12 位已留好
            ax.plot(
                px, map_b + (map_t - map_b) * 0.08, "o",
                color="#C5CDD8", markersize=3.6,
                markerfacecolor="#F7F9FC", markeredgecolor="#C5CDD8",
                markeredgewidth=0.9, zorder=5, antialiased=True,
            )
            ax.text(
                px, month_y, mlab,
                fontproperties=_fp(9.6, "bold"), color=C["ink_mute"],
                ha="center", va="center", zorder=5,
            )
            continue
        py = _py(float(raw))
        ax.plot(
            px, py, "o",
            color=C["navy"], markersize=6.8,
            markerfacecolor="#FFFFFF", markeredgecolor=C["navy"],
            markeredgewidth=1.45, zorder=6, antialiased=True,
        )
        yi_s = _yi_short(float(raw))
        # 點上方；貼頂改下方。首尾點略往內偏，避免跟軸／圖邊黏
        if py + 1.55 <= plot_t + 0.2:
            ty, va = py + 1.55, "bottom"
        else:
            ty, va = max(py - 1.55, label_floor), "top"
        tx = px
        tha = "center"
        if i == 0:
            tx = px + 0.55
            tha = "left"
        elif i == n_p - 1:
            tx = px - 0.55
            tha = "right"
        ax.text(
            tx, ty, yi_s,
            fontproperties=_fp(9.6, "bold"), color=C["navy"],
            ha=tha, va=va, zorder=7,
        )
        ax.text(
            px, month_y, mlab,
            fontproperties=_fp(9.6, "bold"), color=C["ink_soft"],
            ha="center", va="center", zorder=5,
        )


def render_first_glance_png(
    stock_id: str,
    card: dict,
    tape: dict,
    save_path: str,
    db_path: str = None,
    ohlc=None,
    *,
    fundamentals_ready: bool = False,
    fundamentals_dense: bool = False,
) -> str:
    """介紹卡外框＝勝率買點高低卡（H×0.076）。內文回流、字不壓線。180日導航改獨立鈕。

    量字／savefig 與高低卡共用 mpl_render；memo 先查再進 Agg。
    fundamentals_ready=True：查股路徑已在 paint 外 ensure，這裡不再同步重抓網路。
    """
    _ = ohlc
    if not card or card.get("error"):
        return ""
    dbp = db_path or get_db_path()
    if not fundamentals_ready:
        try:
            # 先 ensure 再指紋：缺九月營收時補進庫，memo 才不會鎖死舊八月圖
            from fundamentals import ensure_stock_fundamentals

            ensure_stock_fundamentals(dbp, stock_id)
        except Exception:
            pass
    try:
        from fundamentals import stock_fundamentals_fingerprint

        fund_fp = stock_fundamentals_fingerprint(dbp, stock_id)
    except Exception:
        fund_fp = ()
    memo_key = (
        "glance",
        str(stock_id or ""),
        _lookup_card_fingerprint(card),
        _lookup_tape_fingerprint(tape if isinstance(tape, dict) else {}),
        fund_fp,
        int(GLANCE_PNG_DPI),
        int(LOOKUP_JPEG_QUALITY),
        "match-card-076-fund-rev2line-v81-glance-slim",
        "dense" if fundamentals_dense else "slim",
    )
    hit = _lookup_render_memo_get(memo_key, save_path)
    if hit:
        return hit
    os.makedirs(os.path.dirname(save_path) or ".", exist_ok=True)
    try:
        attach_etf_price_nav(card, db_path)
    except Exception:
        pass
    from chip_tape import fmt_lots
    from decision_card_signals import format_card_query_stamp, volume_headline_rank, volume_rank_pair_text

    try:
        from fundamentals import glance_fundamentals_plain, glance_fund_split_layout

        # fundamentals_ready：paint 外已 ensure／薄檔期已放行；這裡 skip 同步全抓，畫質不變。
        fund_rows = glance_fundamentals_plain(
            stock_id,
            dbp,
            skip_ensure=bool(fundamentals_ready),
            dense=bool(fundamentals_dense),
        )
        fund_split = glance_fund_split_layout(stock_id, dbp)
    except Exception:
        fund_rows = []
        fund_split = None
    try:
        from broker_points import visible_main_cost

        mc = visible_main_cost(card.get("main_cost"))
    except Exception:
        mc = None
    # 主力成本只畫在收盤區（跟高低卡同一格），基本面不再重複一列。
    official_labs = ("類型", "配息", "上次配", "下次除息", "估值", "資券餘額")
    official = [p for p in (fund_rows or []) if str(p[0]) in official_labs]
    rest = [p for p in (fund_rows or []) if str(p[0]) not in official_labs and str(p[0]) != "主力成本"]
    fund_rows = official + rest
    sell_note = ""
    try:
        from sell_discipline import attach_sell, sell_note_short

        attach_sell(card)
        sell_note = str(sell_note_short(card) or "").strip()
    except Exception:
        sell_note = ""
    pink_note = ""
    try:
        pink_note = str(pink_warning_note(card) or "").strip()
    except Exception:
        pink_note = ""
    try:
        from sell_discipline import discipline_box_notes

        footer_src = discipline_box_notes(card, pink_note)
    except Exception:
        footer_src = [n for n in (sell_note, pink_note) if n]
    sa = str((card or {}).get("sell_action") or "")
    if "減碼" in sa:
        footer_src = [f"高低卡要{sa}，現在不要加碼。"]
        if pink_note:
            footer_src.append(pink_note)
    exn = str((card or {}).get("ex_gap_note") or "").strip()
    if exn:
        footer_src = [exn] + [n for n in footer_src if n != exn]
    footer_src = [n for n in footer_src if n][:3]
    # 觀察條：只掛低估名單面標（估值≠買訊）；爆量換手代理不上話筒面
    observe_src = []
    try:
        uvf = (card or {}).get("undervalue_face") or {}
        if uvf.get("hit") and uvf.get("badge_zh"):
            observe_src = [f"{uvf.get('badge_zh')}（估值≠買訊）"]
        elif dbp and stock_id:
            from undervalue_sync import lookup_undervalue_face_badge

            uvf = lookup_undervalue_face_badge(dbp, str(stock_id or ""))
            if uvf.get("hit") and uvf.get("badge_zh"):
                observe_src = [f"{uvf.get('badge_zh')}（估值≠買訊）"]
                card["undervalue_face"] = uvf
    except Exception:
        observe_src = []

    last = (tape or {}).get("last") or {}
    C = _CARD
    fig_w = GLANCE_FIG_W
    inch = 0.076
    pad_x = 2.6
    pane_w = 100 - 2 * pad_x
    inner_l, inner_r = pad_x + 3.2, 100 - pad_x - 3.2
    row_w = inner_r - inner_l
    gap, m_top, m_bot = 1.5, 1.0, 1.15
    head_h, title_band, pane_pad, row_h = 5.7, 3.4, 1.15, 3.7
    badge_h, badge_gap = 3.05, 0.95

    def tw(text, fs, weight=900):
        return _text_w(text, fs, fig_w, weight)

    date_line = str(card.get("query_date") or "")
    clock_line = str(card.get("query_clock") or "")
    if not date_line or not clock_line:
        date_line, clock_line = format_card_query_stamp(
            is_live=bool(card.get("is_live")),
            latest_date=card.get("latest_date"),
            generated_at=card.get("generated_at"),
            emerging=_card_is_emerging(card),
            quote_source=str(card.get("quote_source") or ""),
            listing=str(card.get("listing") or ""),
            stock_id=str(card.get("stock_id") or ""),
        )
    badges = _trim_lookup_badges(
        list(card.get("badges") or []),
        str(card.get("monthly_stage") or ""),
    )
    badges = [
        "長線多頭" if b == "多頭格局" else "長線空頭" if b == "空頭格局" else b
        for b in badges
    ]
    badge_w = [_text_w(b, 10.4, fig_w, 900) + 3.4 for b in badges]
    # 跟高低卡同一套：徽章只佔左欄，右欄留給收盤價；4 顆上二下二。
    badge_rows = _pack_badge_rows(list(zip(badges, badge_w)))
    mc_line_h = 2.45 if mc is not None else 0.0
    n_badge = max(len(badge_rows), 1)
    price_h = (
        8.2 + n_badge * badge_h + (n_badge - 1) * badge_gap
        + mc_line_h + _ohlc_nav_extra_h(card, last)
    )

    gain_n = _finite_num(card.get("gain_pct") if card.get("gain_pct") is not None else card.get("dist_l60"))
    gain = float(gain_n if gain_n is not None else 0)
    dist_h20 = _finite_num(card.get("dist_h20"))
    long_lows = horizon_low_cells(card)
    s20 = card.get("space_20")
    s60 = card.get("space_60")
    _temp_n = _temp_num(card.get("temp_c"))
    vol_lab, vol_n = volume_headline_rank(
        card.get("vol_rank_480") or 99,
        card.get("vol_rank") or 99,
        card.get("vol_rank_60") or 99,
    )
    del vol_lab
    vol_pair = volume_rank_pair_text(
        card.get("vol_rank_480") or 99,
        card.get("vol_rank") or 99,
        card.get("vol_rank_60") or 99,
    )
    show_chips = bool((tape or {}).get("has_chips")) and not bool((tape or {}).get("emerging"))
    chips = [
        ("外資", (tape or {}).get("foreign") or {}),
        ("投信", (tape or {}).get("trust") or {}),
        ("自營", (tape or {}).get("dealer") or {}),
        ("法人", (tape or {}).get("three") or {}),
    ]

    other_pairs = [(str(a), str(b)) for a, b in fund_rows]
    if official:
        other_pairs = [(a, b) for a, b in other_pairs if a != "較去年累計"]
    # 有左右分欄時：月列＋底列由 split 畫；其他（估值／同業）仍走舊格
    split_month_rows = list((fund_split or {}).get("month_rows") or []) if fund_split else []
    split_chart_points = list((fund_split or {}).get("chart_points") or []) if fund_split else []
    split_quarter_boxes = list((fund_split or {}).get("quarter_boxes") or []) if fund_split else []
    split_bottom = list((fund_split or {}).get("bottom") or []) if fund_split else []
    em_rev_chart = bool((fund_split or {}).get("emerging") and split_chart_points)
    if split_month_rows:
        split_labs = {str(r.get("left") or "") for r in split_month_rows}
        split_labs.update(str(a) for a, _ in split_bottom)
        other_pairs = [
            (a, b)
            for a, b in other_pairs
            if a not in split_labs
            and "月'" not in str(a)
            and a not in (
                "毛利", "毛利率", "營益", "營益率", "淨利", "淨利率", "EPS",
                "季營收", "季報", "季毛利／EPS", "第1季", "第2季", "第3季", "第4季",
            )
            and not str(a).startswith("季營收")
        ]
    fund_drawn = []
    floor = 12.0
    for lab, val in other_pairs:
        lab_fs, val_fs = 12.0, 13.0
        lab_w = tw(lab, lab_fs)
        val_avail = max(16.0, pane_w * 0.46)
        raw = str(val or "").strip()
        # 資券：融資／融券能一行就一行；放不下才拆兩行
        if lab == "資券餘額" and "　" in raw and ("融資" in raw and "融券" in raw):
            parts = [p for p in raw.split("　") if p]
            one = "　".join(parts)
            if tw(one, val_fs) <= val_avail:
                vlines = [one]
            else:
                vlines = parts[:2]
        elif str(lab).endswith("月營收") and "億元" in raw:
            # 上行停在億元、下行增減；兩行 ha=right，7／8／9 月與毛利同右緣
            cut = raw.find("億元")
            head = raw[: cut + 2].strip()
            tail = raw[cut + 2 :].lstrip("　 ").strip()
            vlines = [head] + ([tail] if tail else [])
            vlines = vlines[:2]
        else:
            vlines = (_wrap_fit(raw, val_fs, val_avail, fig_w) or [raw])[:2]
        fund_drawn.append((lab, vlines, lab_fs, val_fs))
    note = (tape or {}).get("conflict") or ""
    conflict_lines = _wrap_fit(str(note), 13, row_w, fig_w) if note else []
    wrapped_notes = []
    for n in footer_src:
        wrapped_notes.extend((_wrap_fit(n, 12.5, row_w, fig_w) or [n])[:2])
    wrapped_observe = []
    for n in observe_src:
        wrapped_observe.extend((_wrap_fit(n, 12.5, row_w, fig_w) or [n])[:2])

    lr_box_h, lr_gap = 7.4, 0.95
    space_n_rows = 2 if long_lows else 1
    space_h_raw = title_band + pane_pad + space_n_rows * lr_box_h + (space_n_rows - 1) * lr_gap + pane_pad
    heat_h_raw = title_band + pane_pad + lr_box_h + pane_pad
    # 興櫃：原「空間／位置＋熱度／量能」整段高度改畫月營收折線；上市櫃維持舊兩塊
    # 再加一截高度，折線要有高低卡級的呼吸感，數字／月標不互壓
    if em_rev_chart:
        rev_chart_h = space_h_raw + gap + heat_h_raw + 4.8
        space_h = 0.0
        heat_h = 0.0
    else:
        rev_chart_h = 0.0
        space_h = space_h_raw
        heat_h = heat_h_raw
    chips_h = (
        title_band + pane_pad + 2 * lr_box_h + lr_gap + pane_pad
    ) if show_chips else 0.0
    fund_body = 0.0
    if conflict_lines:
        fund_body += 2.6 * len(conflict_lines)
    # 左月列行高／行距：字級對齊高低卡表（11.2），行距跟著拉開
    split_row_h = 4.15
    split_gap = 0.52
    if split_month_rows:
        # 左月列｜右季合計框（折線已上移，這裡不再排 chart）
        fund_body += len(split_month_rows) * (split_row_h + split_gap) + 1.6
        if split_bottom:
            fund_body += 8.2 + 1.2  # 底列季標＋毛利／營益／淨利／EPS（字級對齊高低卡）
    fund_box_hs = []
    for lab, vlines, _, _ in fund_drawn:
        is_month = (
            str(lab).endswith("月營收")
            and len(vlines) > 1
            and any(k in str(vlines[1]) for k in ("月增", "年增", "累年增", "月減"))
        )
        fund_box_hs.append(lr_box_h if (is_month or len(vlines) > 1) else 5.8)
    if fund_box_hs:
        fund_body += sum(fund_box_hs) + 0.7 * (len(fund_box_hs) - 1)
    fund_h = (title_band + pane_pad + max(fund_body, 3.3) + pane_pad + 1.2) if (
        fund_drawn or conflict_lines or split_month_rows
    ) else 0.0
    note_h = (3.2 + 2.55 * len(wrapped_notes) + 1.0) if wrapped_notes else 0.0
    observe_h = (3.2 + 2.55 * len(wrapped_observe) + 1.0) if wrapped_observe else 0.0

    def _glance_stack(gap_v: float):
        if em_rev_chart:
            rev_h = space_h_raw + gap_v + heat_h_raw + 4.8
            sp_h = 0.0
            ht_h = 0.0
        else:
            rev_h = 0.0
            sp_h = space_h_raw
            ht_h = heat_h_raw
        ch_h = (
            title_band + pane_pad + 2 * lr_box_h + lr_gap + pane_pad
        ) if show_chips else 0.0
        tot = (
            m_top + head_h + gap_v + price_h
            + (gap_v + rev_h if rev_h else 0)
            + (gap_v + sp_h if sp_h else 0)
            + (gap_v + ht_h if ht_h else 0)
            + (gap_v + ch_h if ch_h else 0)
            + (gap_v + fund_h if fund_h else 0)
            + (gap_v + observe_h if observe_h else 0)
            + (gap_v + note_h if note_h else 0)
            + m_bot
        )
        return tot, rev_h, sp_h, ht_h, ch_h

    H, rev_chart_h, space_h, heat_h, chips_h = _glance_stack(gap)
    # 外框＝勝率買點高低卡：同一寬、同一 H×0.076 英吋高，不准加高底、不准 4.8 下限
    card_inch = _decision_card_stack_h(card) * 0.076
    target_h = card_inch / inch
    flex = 1 + sum(
        1 for v in (rev_chart_h, space_h, heat_h, chips_h, fund_h, observe_h, note_h) if v
    )
    if flex and abs(H - target_h) > 0.35:
        gap = min(2.6, max(0.85, gap + (target_h - H) / flex))
        H, rev_chart_h, space_h, heat_h, chips_h = _glance_stack(gap)
    fig = _new_lookup_figure((fig_w, card_inch), GLANCE_PNG_DPI, C["page"])
    ax = fig.add_subplot(111)
    ax.set_xlim(0, 100)
    ax.set_ylim(0, H)
    ax.axis("off")
    fig.subplots_adjust(left=0.026, right=0.974, top=0.99, bottom=0.012)

    def pane(x, y, w, h, ec=C["line"], fc=C["panel"], r=0.9):
        ax.add_patch(patches.FancyBboxPatch(
            (x + 0.32, y - 0.40), w, h, boxstyle=f"round,pad=0,rounding_size={r}",
            facecolor=C["shadow"], edgecolor="none", zorder=1))
        ax.add_patch(patches.FancyBboxPatch(
            (x, y), w, h, boxstyle=f"round,pad=0,rounding_size={r}",
            facecolor=fc, edgecolor=ec, linewidth=1.1, zorder=2))

    def sec_title(x, cy, text, ink, sub=""):
        ax.add_patch(patches.FancyBboxPatch(
            (x, cy - 1.2), 0.9, 2.4, boxstyle="round,pad=0,rounding_size=0.42",
            facecolor=ink, edgecolor="none", zorder=3))
        ax.text(x + 2.1, cy, text, fontproperties=_fp(13.5, "bold"), color=ink, va="center", zorder=3)
        if sub:
            sub_x = x + 2.1 + tw(text, 13.5) + 1.9
            if sub_x + tw(sub, 9.6) < inner_r - 0.4:
                ax.text(sub_x, cy, sub, fontproperties=_fp(9.6), color=C["ink_soft"], va="center", zorder=3)

    y = H - m_top - head_h
    ax.add_patch(patches.FancyBboxPatch(
        (pad_x, y), pane_w, head_h, boxstyle="round,pad=0,rounding_size=0.85",
        facecolor=C["navy"], edgecolor="none", zorder=2))
    code = str(card.get("stock_id") or stock_id)
    name = str(card.get("stock_name") or "")
    title_cy = y + head_h / 2
    ax.text(pad_x + 2.6, title_cy, code, fontproperties=_fp(22, "bold"), color="#FFFFFF", va="center", zorder=3)
    name_x = pad_x + 2.6 + tw(code, 22) + 1.8
    ax.text(name_x, title_cy, name, fontproperties=_fp(20, "bold"), color="#FFFFFF", va="center", zorder=3)
    brand_x = 100 - pad_x - 2.6
    stamp = f"{date_line}  {clock_line}".strip() if clock_line else (date_line or _fmt_md(card.get("latest_date")))
    cursor = name_x + tw(name, 20) + 1.8
    right_limit = brand_x - tw(stamp, 11.2) - 3.4
    listing, industry, etf_kind = _title_listing_and_industry(card)
    event = _title_event_text(card)
    news = str(card.get("news_label") or "").strip()
    if not news:
        from money_flow import industry_flow_tag

        news = industry_flow_tag(card.get("industry_flow") or "")
        if news == "資金流入":
            news = "族群流入"
        elif news == "資金流出":
            news = "族群流出"
    kind_lead = "" if (etf_kind and etf_kind in name) else etf_kind
    lead = "　".join(x for x in (listing, kind_lead) if x)
    for text, fs, color in fit_title_bar_extras(
        industry, event, right_limit - cursor, tw, news=news, lead=lead
    ):
        ax.text(cursor, title_cy, text, fontproperties=_fp(fs), color=color, va="center", zorder=3)
        cursor += tw(text, fs) + 1.8
    _paint_title_stamp(
        ax, tw, C, brand_x, title_cy, stamp, clock_line,
        _card_ohlc_tuple(card, None),
    )

    # 左：今開高低／昨收＋徽章；右：現價或收盤。兩欄分開，不要互壓。
    # 價／昨收／漲跌一律決策卡（與高低卡同源）；tape 只補籌碼，不准用庫內昨收蓋掉盤中現價。
    y -= gap + price_h
    pane(pad_x, y, pane_w, price_h)
    try:
        from live_quote import display_quote_from_card

        dq = display_quote_from_card(card) or {}
    except Exception:
        dq = {}
    if dq.get("close"):
        close_v = dq["close"]
        prev_c = float(dq.get("prev_close") or dq.get("prev") or 0)
        chg = float(dq.get("change_pct") if dq.get("change_pct") is not None else 0)
        chg_amt = dq.get("change")
        if chg_amt is None and prev_c and close_v is not None:
            chg_amt = float(close_v) - prev_c
        price_last = {
            "open": dq.get("open"),
            "high": dq.get("high"),
            "low": dq.get("low"),
            "close": close_v,
            "yesterday_close": prev_c if prev_c else None,
            "prev_close": prev_c if prev_c else None,
        }
    else:
        close_v = card.get("close")
        if close_v is None and last.get("close") is not None:
            close_v = last.get("close")
        prev_c = float(card.get("prev_close") or last.get("yesterday_close") or 0)
        chg = float(card.get("change_pct") or 0)
        chg_amt = (float(close_v) - prev_c) if prev_c and close_v is not None else None
        # 硬閘：現價＝昨收却非零％＝互打 bug
        if prev_c and close_v is not None and abs(float(close_v) - prev_c) < 1e-9:
            chg = 0.0
            chg_amt = 0.0
        price_last = {
            "open": card.get("open") if card.get("open") is not None else last.get("open"),
            "high": card.get("high") if card.get("high") is not None else last.get("high"),
            "low": card.get("low") if card.get("low") is not None else last.get("low"),
            "close": close_v,
            "yesterday_close": prev_c if prev_c else last.get("yesterday_close"),
            "prev_close": prev_c if prev_c else None,
        }
    chg_c = _close_chg_color(chg, C)
    close_s = _fmt_price(close_v)
    chg_bits = _close_move_bits(chg, chg_amt)
    _paint_close_right(ax, tw, C, inner_r, y, price_h, close_s, chg_c, chg_bits, card, price_last)
    _paint_price_left(ax, tw, C, inner_l, y, price_h, card, price_last, prev_c, mc)
    for row_i, brow in enumerate(badge_rows):
        by = _price_badge_row_y(y, row_i, badge_h, badge_gap)
        bx = inner_l
        for btxt, bw in brow:
            b_bg, b_fg = _badge_style(btxt)
            solid = b_fg == C["white"]
            ax.add_patch(patches.FancyBboxPatch(
                (bx, by), bw, badge_h, boxstyle="round,pad=0,rounding_size=0.55",
                facecolor=b_bg, edgecolor=b_bg if solid else C["line"],
                linewidth=0 if solid else 0.9, zorder=3))
            ax.text(bx + bw / 2, by + badge_h / 2, btxt, fontproperties=_fp(10.2, "bold"),
                    color=b_fg, ha="center", va="center", zorder=4)
            bx += bw + 1.7

    inner_x = pad_x + 2.2
    box_gap_x = 1.7

    def row_xs(n):
        bw = (100 - 2 * inner_x - (n - 1) * box_gap_x) / float(max(n, 1))
        return bw, [inner_x + i * (bw + box_gap_x) for i in range(n)]

    def paint_lr_row(y_box, specs):
        bw, xs = row_xs(len(specs))
        for x0, spec in zip(xs, specs):
            _paint_lr_box(ax, x0, y_box, bw, lr_box_h, **spec)

    # 興櫃：空間＋熱度整段改畫月營收折線（質感版）；上市櫃維持原兩塊
    if rev_chart_h:
        y -= gap + rev_chart_h
        pane(pad_x, y, pane_w, rev_chart_h)
        sec_title(
            pad_x + 2.6,
            y + rev_chart_h - title_band / 2,
            "月營收",
            C["navy"],
            sub="官方公告　單位億元",
        )
        chart_inner_y = y + pane_pad
        chart_inner_h = rev_chart_h - title_band - 2 * pane_pad
        _paint_emerging_revenue_line(
            ax,
            split_chart_points,
            x0=inner_x,
            y0=chart_inner_y,
            w=100 - 2 * inner_x,
            h=chart_inner_h,
            C=C,
            tw=tw,
        )
    else:
        y -= gap + space_h
        pane(pad_x, y, pane_w, space_h)
        sec_title(pad_x + 2.6, y + space_h - title_band / 2, "空間／位置", C["navy"],
                  sub="獲利＝近60個日曆天收盤低算上來")
        hi_fc, hi_ec = C["white"], C["line"]
        try:
            if dist_h20 is not None and float(dist_h20) >= -1.5:
                hi_fc, hi_ec = C["hi_fill"], C["hi_line"]
        except (TypeError, ValueError):
            pass
        d20s = _fmt_dist(dist_h20)
        hi_dc = C["down"] if (dist_h20 is not None and float(dist_h20) < 0) else C["up"]
        _, pfg = _glance_kv_pill(*_profit_heat_draw(gain, None, C["white"]))
        profit_c = C["up"] if pfg == C["white"] else pfg
        space_top = [
            {
                "lab": "20日高點", "primary": _fmt_price(card.get("h20")),
                "secondary": f"({d20s})" if d20s != "—" else d20s,
                "lab_c": C["hi_ink"], "prim_c": C["ink"], "sec_c": hi_dc,
                "fc": hi_fc, "ec": hi_ec,
            },
            {
                "lab": "獲利", "primary": f"{gain:+.1f}%", "secondary": "近60日低",
                "lab_c": C["ink_soft"], "prim_c": profit_c, "sec_c": C["ink_mute"],
                "fc": C["white"], "ec": C["line"],
            },
            {
                "lab": "月／季空間",
                "primary": f"{s20}%" if s20 is not None else "—",
                "secondary": f"{s60}%" if s60 is not None else None,
                "lab_c": C["ink_soft"], "prim_c": C["ink"], "sec_c": C["ink_soft"],
                "fc": C["white"], "ec": C["line"],
            },
        ]
        top_y = y + space_h - title_band - pane_pad - lr_box_h
        paint_lr_row(top_y, space_top)
        if long_lows:
            low_specs = []
            for lab, px, dist in long_lows[:3]:
                lo_fc, lo_ec = C["white"], C["line"]
                try:
                    if dist is not None and float(dist) <= 0.35:
                        lo_fc, lo_ec = C["lo_fill"], C["lo_line"]
                except (TypeError, ValueError):
                    pass
                d = _fmt_dist(dist)
                low_specs.append({
                    "lab": f"{str(lab).replace('低', '')}日低點" if str(lab).endswith("低") else str(lab),
                    "primary": _fmt_price(px),
                    "secondary": f"({d})" if d != "—" else d,
                    "lab_c": C["lo_ink"], "prim_c": C["ink"], "sec_c": C["up"],
                    "fc": lo_fc, "ec": lo_ec,
                })
            paint_lr_row(top_y - lr_box_h - lr_gap, low_specs)

        y -= gap + heat_h
        pane(pad_x, y, pane_w, heat_h)
        sec_title(pad_x + 2.6, y + heat_h - title_band / 2, "熱度／量能", C["navy"])
        _, tfg = _glance_kv_pill(*_temp_heat_draw(_temp_n, C["white"]))
        _, vfg = _glance_kv_pill(*_vol_heat_draw(int(vol_n or 99), C["white"]))
        temp_c = C["ink"] if tfg == C["white"] else tfg
        vol_c = C["ink"] if vfg == C["white"] else vfg
        vol_prim, vol_sec = _vol_rank_lr_lines(vol_pair)
        vol_line = str(((tape or {}).get("volume") or {}).get("line") or "—")
        heat_specs = [
            {
                "lab": "溫度", "primary": str(card.get("temp_c") or "—"), "secondary": None,
                "lab_c": C["ink_soft"], "prim_c": temp_c,
                "fc": C["white"], "ec": C["line"],
            },
            {
                "lab": "量排名", "primary": vol_prim, "secondary": vol_sec,
                "lab_c": C["ink_soft"], "prim_c": vol_c, "sec_c": C["ink_mute"],
                "fc": C["white"], "ec": C["line"],
            },
            {
                "lab": "量比", "primary": vol_line, "secondary": None,
                "lab_c": C["ink_soft"], "prim_c": C["ink"],
                "fc": C["white"], "ec": C["line"], "prim_fs": 13.0,
            },
        ]
        paint_lr_row(y + heat_h - title_band - pane_pad - lr_box_h, heat_specs)

    if show_chips:
        y -= gap + chips_h
        pane(pad_x, y, pane_w, chips_h)
        sec_title(pad_x + 2.6, y + chips_h - title_band / 2, "籌碼（張）", C["navy"])
        inst = f"佔量 {(tape or {}).get('inst_pct', 0):+.1f}%＝法人÷成交"
        asof = str((tape or {}).get("chip_asof_label") or "").strip()
        if asof:
            inst = f"截至 {asof}　{inst}"
        if inner_r - tw(inst, 11) > pad_x + 2.6 + tw("籌碼（張）", 13.5) + 6.0:
            ax.text(inner_r, y + chips_h - title_band / 2, inst, fontproperties=_fp(11),
                    color=C["ink_soft"], ha="right", va="center", zorder=3)
        lots_of = {nm: fmt_lots(int(item.get("net") or 0)) for nm, item in chips}
        phrase_of = {nm: (item.get("phrase") or "—") for nm, item in chips}
        chip_specs = []
        for nm, item in chips:
            net = int(item.get("net") or 0)
            cc = C["up"] if net > 0 else (C["down"] if net < 0 else C["ink_soft"])
            chip_specs.append({
                "lab": nm, "primary": lots_of[nm], "secondary": phrase_of[nm],
                "lab_c": C["ink"], "prim_c": cc, "sec_c": cc,
                "fc": C["white"], "ec": C["line"],
            })
        chip_top = y + chips_h - title_band - pane_pad - lr_box_h
        paint_lr_row(chip_top, chip_specs[:2])
        paint_lr_row(chip_top - lr_box_h - lr_gap, chip_specs[2:4])

    if fund_h:
        y -= gap + fund_h
        pane(pad_x, y, pane_w, fund_h)
        sec_title(pad_x + 2.6, y + fund_h - title_band / 2, "ETF" if card.get("etf_kind") else "基本面", C["navy"])
        fy = y + fund_h - title_band - pane_pad
        fund_floor = y + pane_pad
        for ln in conflict_lines:
            if fy - 1.2 < fund_floor:
                break
            fy -= 2.6
            ax.text(inner_l, fy + 1.3, ln, fontproperties=_fp(13, "bold"), color=C["hi_ink"],
                    ha="left", va="center", zorder=3)
        fw = 100 - 2 * inner_x
        # 興櫃專用：左對齊月列｜右季合計框（折線已移到上方月營收區）
        if split_month_rows and (fund_split or {}).get("emerging"):
            left_w = fw * 0.58
            q_gap = 1.1
            q_x = inner_x + left_w + q_gap
            q_w = fw - left_w - q_gap
            n_m = len(split_month_rows)
            block_h = n_m * split_row_h + max(0, n_m - 1) * split_gap
            if fy - block_h >= fund_floor - 0.2:
                block_top = fy
                block_bot = fy - block_h
                # 左欄外框＋月列
                ax.add_patch(patches.FancyBboxPatch(
                    (inner_x, block_bot), left_w, block_h,
                    boxstyle="round,pad=0,rounding_size=0.45",
                    facecolor=C["white"], edgecolor=C["line"], linewidth=0.9, zorder=2))
                # 左欄：日期｜億元｜月增減 — 三欄單位對齊；空槽淡字 —
                date_x = inner_x + 1.05
                yi_right = inner_x + left_w * 0.42
                mom_x = inner_x + left_w * 0.48
                ym_to_i = {}
                for i, mr in enumerate(split_month_rows):
                    row_top = block_top - i * (split_row_h + split_gap)
                    cy = row_top - split_row_h / 2
                    if i > 0:
                        ax.plot(
                            [inner_x + 0.7, inner_x + left_w - 0.7],
                            [row_top + split_gap / 2, row_top + split_gap / 2],
                            color=C["line"], lw=0.65, solid_capstyle="round", zorder=3,
                        )
                    date_lab = str(mr.get("date_lab") or "")
                    yi_lab = str(mr.get("yi_lab") or "")
                    phrase = str(mr.get("mom_phrase") or "")
                    tone = str(mr.get("mom_tone") or "flat")
                    has = bool(mr.get("has_data", True))
                    ink = C["ink"] if has else C["ink_mute"]
                    mom_c = (
                        C["up"] if tone == "up" else (C["ink"] if tone == "down" else C["ink_soft"])
                    ) if has else C["ink_mute"]
                    ax.text(date_x, cy, date_lab, fontproperties=_fp(11.2, "bold"),
                            color=ink, va="center", ha="left", zorder=4)
                    ax.text(yi_right, cy, yi_lab, fontproperties=_fp(11.2, "bold"),
                            color=ink, va="center", ha="right", zorder=4)
                    if phrase:
                        # 月增減欄：字級跟高低卡表內同階；超出才縮
                        mom_avail = max(6.0, left_w - (mom_x - inner_x) - 0.9)
                        mom_fs = 11.0
                        while mom_fs > 9.0 and tw(phrase, mom_fs) > mom_avail:
                            mom_fs -= 0.25
                        ax.text(mom_x, cy, phrase, fontproperties=_fp(mom_fs, "bold"),
                                color=mom_c, va="center", ha="left", zorder=4)
                    ym = str(mr.get("yyyymm") or "")
                    if ym:
                        ym_to_i[ym] = i
                # 右欄：完整季各一個置中框（對齊該季三個月列）
                ax.add_patch(patches.FancyBboxPatch(
                    (q_x, block_bot), q_w, block_h,
                    boxstyle="round,pad=0,rounding_size=0.45",
                    facecolor="#FBFCFD", edgecolor=C["line"], linewidth=0.9, zorder=2))
                covered = set()

                def _fit_center(txt: str, fs0: float, avail: float, fs_min: float = 7.4) -> float:
                    fs = fs0
                    while fs > fs_min and tw(txt, fs) > avail:
                        fs -= 0.25
                    return fs

                for qb in split_quarter_boxes:
                    ms = [str(m) for m in (qb.get("yyyymms") or []) if str(m) in ym_to_i]
                    if len(ms) < 3:
                        continue
                    idxs = sorted(ym_to_i[m] for m in ms)
                    i0, i1 = idxs[0], idxs[-1]
                    # 必須連號三個月（同一季列在一起）
                    if idxs != list(range(i0, i1 + 1)) or (i1 - i0 + 1) != 3:
                        continue
                    for m in ms:
                        covered.add(m)
                    box_top = block_top - i0 * (split_row_h + split_gap)
                    box_bot = block_top - i1 * (split_row_h + split_gap) - split_row_h
                    bh = box_top - box_bot
                    pad_in = 0.55
                    ax.add_patch(patches.FancyBboxPatch(
                        (q_x + pad_in, box_bot + 0.45), q_w - 2 * pad_in, bh - 0.9,
                        boxstyle="round,pad=0,rounding_size=0.4",
                        facecolor=C["white"], edgecolor="#D7DEE8", linewidth=0.9, zorder=3))
                    # 左右半：左＝季營收三行（拉開間距）；右＝該季官方 EPS
                    # 季號 1–4 紅字；營收／EPS 優於上季亦紅字
                    title = str(qb.get("title") or "").strip()
                    amount = str(qb.get("amount") or "").strip()
                    trend = str(qb.get("trend") or "").strip()
                    eps_lab = str(qb.get("eps_lab") or "").strip()
                    rev_better = bool(qb.get("rev_better"))
                    eps_better = bool(qb.get("eps_better"))
                    if not (title or amount):
                        text = str(qb.get("text") or "").strip()
                        chunks = [c for c in text.split("　") if c]
                        title = chunks[0] if chunks else text
                        amount = chunks[1] if len(chunks) > 1 else ""
                        trend = chunks[2] if len(chunks) > 2 else ""
                    box_inner_left = q_x + pad_in + 0.35
                    box_inner_right = q_x + q_w - pad_in - 0.35
                    box_inner_top = box_top - 0.9
                    box_inner_bot = box_bot + 0.9
                    ih = max(box_inner_top - box_inner_bot, 4.0)
                    mid_x = (box_inner_left + box_inner_right) * 0.5
                    ax.plot(
                        [mid_x, mid_x],
                        [box_inner_bot + 0.35, box_inner_top - 0.35],
                        color="#E2E8F0",
                        lw=0.85,
                        zorder=3.5,
                        solid_capstyle="round",
                    )
                    left_avail = max(3.2, mid_x - box_inner_left - 0.55)
                    right_avail = max(3.0, box_inner_right - mid_x - 0.55)
                    left_cx = (box_inner_left + mid_x) * 0.5
                    right_cx = (mid_x + box_inner_right) * 0.5
                    red = C["up"]

                    def _paint_title_season_red(cx0: float, yy0: float, raw: str, fs0: float) -> None:
                        """第N季合計：N＝1–4 紅字，其餘海軍藍。"""
                        m = re.match(r"^(第)([1-4])(季.*)$", str(raw or ""))
                        if not m:
                            ax.text(
                                cx0, yy0, raw,
                                fontproperties=_fp(fs0, "bold"),
                                color=C["navy"], ha="center", va="center", zorder=4,
                            )
                            return
                        pre, digit, post = m.group(1), m.group(2), m.group(3)
                        w_pre = tw(pre, fs0)
                        w_d = tw(digit, fs0)
                        w_post = tw(post, fs0)
                        x0 = cx0 - (w_pre + w_d + w_post) * 0.5
                        ax.text(
                            x0, yy0, pre,
                            fontproperties=_fp(fs0, "bold"),
                            color=C["navy"], ha="left", va="center", zorder=4,
                        )
                        ax.text(
                            x0 + w_pre, yy0, digit,
                            fontproperties=_fp(fs0, "bold"),
                            color=red, ha="left", va="center", zorder=4,
                        )
                        ax.text(
                            x0 + w_pre + w_d, yy0, post,
                            fontproperties=_fp(fs0, "bold"),
                            color=C["navy"], ha="left", va="center", zorder=4,
                        )

                    lines = [x for x in (title, amount, trend) if x]
                    if len(lines) >= 3:
                        # 上／中／下拉開：約 18% 邊距，三行不黏
                        ys = (
                            box_inner_bot + ih * 0.84,
                            box_inner_bot + ih * 0.50,
                            box_inner_bot + ih * 0.16,
                        )
                        title_fs = _fit_center(title, 10.6, left_avail)
                        amt_fs = _fit_center(amount, 12.2, left_avail)
                        trend_fs = _fit_center(trend, 9.8, left_avail, fs_min=8.4)
                        _paint_title_season_red(left_cx, ys[0], title, title_fs)
                        ax.text(
                            left_cx, ys[1], amount,
                            fontproperties=_fp(amt_fs, "bold"),
                            color=red if rev_better else C["ink"],
                            ha="center", va="center", zorder=4,
                        )
                        ax.text(
                            left_cx, ys[2], trend,
                            fontproperties=_fp(trend_fs, "bold"),
                            color=C["ink_soft"], ha="center", va="center", zorder=4,
                        )
                    elif len(lines) == 2:
                        ys = (
                            box_inner_bot + ih * 0.70,
                            box_inner_bot + ih * 0.30,
                        )
                        if lines[0] == title or str(lines[0]).startswith("第"):
                            _paint_title_season_red(
                                left_cx, ys[0], lines[0],
                                _fit_center(lines[0], 10.6, left_avail),
                            )
                        else:
                            ax.text(
                                left_cx, ys[0], lines[0],
                                fontproperties=_fp(_fit_center(lines[0], 10.6, left_avail), "bold"),
                                color=C["navy"], ha="center", va="center", zorder=4,
                            )
                        ax.text(
                            left_cx, ys[1], lines[1],
                            fontproperties=_fp(_fit_center(lines[1], 12.2, left_avail), "bold"),
                            color=red if (rev_better and lines[1] == amount) else C["ink"],
                            ha="center", va="center", zorder=4,
                        )
                    elif lines:
                        if str(lines[0]).startswith("第"):
                            _paint_title_season_red(
                                left_cx, (box_inner_top + box_inner_bot) / 2, lines[0],
                                _fit_center(lines[0], 10.6, left_avail),
                            )
                        else:
                            ax.text(
                                left_cx, (box_inner_top + box_inner_bot) / 2, lines[0],
                                fontproperties=_fp(_fit_center(lines[0], 10.6, left_avail), "bold"),
                                color=C["navy"], ha="center", va="center", zorder=4,
                            )
                    if eps_lab:
                        ax.text(
                            right_cx,
                            box_inner_bot + ih * 0.70,
                            "EPS",
                            fontproperties=_fp(_fit_center("EPS", 10.2, right_avail), "bold"),
                            color=C["navy"],
                            ha="center",
                            va="center",
                            zorder=4,
                        )
                        ax.text(
                            right_cx,
                            box_inner_bot + ih * 0.30,
                            eps_lab,
                            fontproperties=_fp(_fit_center(eps_lab, 12.4, right_avail), "bold"),
                            color=red if eps_better else C["ink"],
                            ha="center",
                            va="center",
                            zorder=4,
                        )
                    else:
                        ax.text(
                            right_cx,
                            (box_inner_top + box_inner_bot) / 2,
                            "EPS —",
                            fontproperties=_fp(_fit_center("EPS —", 9.6, right_avail, fs_min=8.0), "bold"),
                            color=C["ink_mute"],
                            ha="center",
                            va="center",
                            zorder=4,
                        )
                # 未滿三個月的季：有任一官方月才淡字；全年空槽季留白等補
                for season in (1, 2, 3, 4):
                    idxs = []
                    any_data = False
                    for i, mr in enumerate(split_month_rows):
                        ym = str(mr.get("yyyymm") or "")
                        if len(ym) < 6:
                            continue
                        mon = int(ym[4:6])
                        if (mon - 1) // 3 + 1 != season:
                            continue
                        idxs.append(i)
                        if mr.get("has_data"):
                            any_data = True
                    if not idxs or not any_data:
                        continue
                    if all(str(split_month_rows[i].get("yyyymm") or "") in covered for i in idxs):
                        continue
                    i0, i1 = min(idxs), max(idxs)
                    box_top = block_top - i0 * (split_row_h + split_gap)
                    box_bot = block_top - i1 * (split_row_h + split_gap) - split_row_h
                    pad_in = 0.55
                    ax.add_patch(patches.FancyBboxPatch(
                        (q_x + pad_in, box_bot + 0.45), q_w - 2 * pad_in,
                        (box_top - box_bot) - 0.9,
                        boxstyle="round,pad=0,rounding_size=0.4",
                        facecolor="#F3F5F8", edgecolor="#D7DEE8", linewidth=0.85,
                        linestyle="--", zorder=3))
                    cy = (box_top + box_bot) / 2
                    # 短兩行，框內置中，不准溢出
                    ax.text(
                        q_x + q_w / 2,
                        cy + 1.15,
                        "未滿三月",
                        fontproperties=_fp(10.5, "bold"),
                        color=C["ink_mute"],
                        ha="center",
                        va="center",
                        zorder=4,
                    )
                    ax.text(
                        q_x + q_w / 2,
                        cy - 1.15,
                        "暫不彙季",
                        fontproperties=_fp(10.5, "bold"),
                        color=C["ink_mute"],
                        ha="center",
                        va="center",
                        zorder=4,
                    )
                fy = block_bot - split_gap
            split_bottom_season = str((fund_split or {}).get("bottom_season") or "").strip()
            if split_bottom and fy - 7.2 >= fund_floor - 0.3:
                fy -= 0.45
                if split_bottom_season:
                    ax.text(
                        inner_x + 0.2, fy - 0.15, split_bottom_season,
                        fontproperties=_fp(11.2, "bold"), color=C["tbl_ink"],
                        ha="left", va="top", zorder=3,
                    )
                    fy -= 2.45
                n_b = len(split_bottom)
                bw = (fw - (n_b - 1) * 1.05) / float(max(n_b, 1))
                bh = 6.2
                fy -= bh
                for i, (blab, bval) in enumerate(split_bottom):
                    bx = inner_x + i * (bw + 1.05)
                    ax.add_patch(patches.FancyBboxPatch(
                        (bx, fy), bw, bh,
                        boxstyle="round,pad=0,rounding_size=0.45",
                        facecolor=C["white"], edgecolor=C["line"], linewidth=0.9, zorder=2))
                    # 對齊高低卡左右格：標籤 normal、數字 bold
                    ax.text(bx + bw / 2, fy + bh * 0.68, str(blab),
                            fontproperties=_fp(11.0, "normal"), color=C["ink_soft"],
                            ha="center", va="center", zorder=3)
                    val_s = str(bval)
                    vfs = 13.0
                    while vfs > 10.0 and tw(val_s, vfs) > max(4.0, bw - 1.2):
                        vfs -= 0.25
                    ax.text(bx + bw / 2, fy + bh * 0.32, val_s,
                            fontproperties=_fp(vfs, "bold"), color=C["ink"],
                            ha="center", va="center", zorder=3)
                fy -= 0.55
        for lab, vlines, lab_fs, val_fs in fund_drawn:
            # 近窗月營收：一律兩行高度（月增％／說明上下；單行說明垂直置中）
            month_growth = (
                str(lab).endswith("月營收")
                and len(vlines) > 1
                and any(k in str(vlines[1]) for k in ("月增", "年增", "累年增", "月減"))
            )
            fh = lr_box_h if (month_growth or len(vlines) > 1) else 5.8
            if fy - fh < fund_floor - 0.2:
                break
            fy -= fh
            # 基本面數值欄一律靠右（與季營收／毛利同套），單位對齊；不准上半左下半右
            if month_growth:
                _paint_month_revenue_row(
                    ax, inner_x, fy, fw, fh, lab, vlines[0], vlines[1],
                    C=C, lab_fs=11.5, amount_fs=13.0, narr_fs=11.5,
                )
            else:
                _paint_lr_box(
                    ax, inner_x, fy, fw, fh, lab, vlines[0],
                    vlines[1] if len(vlines) > 1 else None,
                    lab_c=C["ink_soft"], prim_c=C["ink"], sec_c=C["ink_soft"],
                    fc=C["white"], ec=C["line"], lab_fs=11.5, prim_fs=13.0, sec_fs=11.5,
                    value_ha="right",
                )
            fy -= 0.7

    if observe_h:
        y -= gap + observe_h
        pane(pad_x, y, pane_w, observe_h, fc="#FFF3E0", ec="#E65100")
        ax.text(
            inner_l, y + observe_h - 1.55, "觀察",
            fontproperties=_fp(12, "bold"), color="#E65100", va="center", zorder=3,
        )
        oy = y + observe_h - 4.0
        for ln in wrapped_observe:
            nw = min(tw(ln, 12.5) + 2.6, inner_r - inner_l + 0.6)
            ax.add_patch(patches.FancyBboxPatch(
                (inner_l - 0.8, oy - 1.2), nw, 2.4,
                boxstyle="round,pad=0,rounding_size=0.4",
                facecolor="#FFE0B2", edgecolor="none", zorder=3))
            ax.text(
                inner_l, oy, ln, fontproperties=_fp(12.5, "bold"),
                color="#E65100", va="center", zorder=4,
            )
            oy -= 2.55

    if note_h:
        y -= gap + note_h
        sell_act = str(card.get("sell_action") or "")
        note_fc = C["cut_fill"] if sell_act == "直接減碼" else C["hi_fill"]
        note_ec = C["cut_line"] if sell_act == "直接減碼" else C["hi_line"]
        pane(pad_x, y, pane_w, note_h, fc=note_fc, ec=note_ec)
        ax.text(inner_l, y + note_h - 1.55, "紀律", fontproperties=_fp(12, "bold"), color="#AD1457", va="center", zorder=3)
        ny = y + note_h - 4.0
        for ln in wrapped_notes:
            wash = "#FCE7F3" if sell_act == "直接減碼" else C["cut_fill"]
            nw = min(tw(ln, 12.5) + 2.6, inner_r - inner_l + 0.6)
            ax.add_patch(patches.FancyBboxPatch(
                (inner_l - 0.8, ny - 1.2), nw, 2.4,
                boxstyle="round,pad=0,rounding_size=0.4",
                facecolor=wash, edgecolor="none", zorder=3))
            ax.text(inner_l, ny, ln, fontproperties=_fp(12.5, "bold"), color="#AD1457", va="center", zorder=4)
            ny -= 2.55

    # LAB-ONLY：介紹圖如何賣／相對高點協助文案延伸（旗標預設關＝no-op）
    _maybe_lab_lookup_marks(ax, None, None, chart_kind="glance", card=card)

    save_path = _savefig_lookup_png(fig, save_path, GLANCE_PNG_DPI)
    _close_lookup_figure(fig)
    _lookup_render_memo_put(memo_key, save_path)
    return save_path


# 導航箭頭配色：(淡底, 尖端墨水)。各 kind 墨水必須色相可辨（勿近紫／近綠互撞）。
# 高：紫＝觸發、橙＝脫離、洋紅空心＝接近；低：綠＝20低、深藍＝60低、青绿＝脫離。
# 殘影（仍貼高低）單獨灰藍，不准跟觸發／脫離同色半透明混。


_NAV_TONE = {
    "h20": ("#F3E5F5", "#6A1B9A"),       # 紫：20 高觸發
    "h20_near": ("#FCE4EC", "#AD1457"),   # 洋紅空心：接近 20 高
    "h20_leave": ("#FFF3E0", "#E65100"),  # 橙：20 高脫離（跟紫拉開）
    "l20": ("#E8F5E9", "#2E7D32"),        # 綠：20 低觸發
    "l20_near": ("#F1F8E9", "#558B2F"),   # 橄欖空心：接近 20 低
    "l20_leave": ("#E0F2F1", "#00838F"),  # 青：20 低脫離
    "l60": ("#E3F2FD", "#1565C0"),        # 藍：60 低（跟綠／青拉開）
}

# 殘影尾：仍貼 20/60 高低、不當新觸發。灰藍半透明，圖例必標。
_NAV_GHOST = ("#ECEFF1", "#607D8B")

# 量能列：三角＋底帶同一語意；藍底＝月波動低（不是裝飾）。
_NAV_SIG = {
    "vol_a": "#6A1B9A",
    "warn": "#E53935",
    "warn_band": "#FFCDD2",
    "vol_low": "#0288D1",       # 藍三角：跟 60 低／買點深藍分開一點
    "vol_low_band": "#90CAF9",  # 藍底＝月波動低本體，必進圖例
}

# 黃金買點進出箭頭：買＝藍向上、賣＝橙向下。不是紅箭頭買訊。
_NAV_TRADE_BUY = "#1565C0"
_NAV_TRADE_SELL = "#E64A19"
# 買點藍箭＝原設定全面 ×1.5（原 arrow_h×1.12／hw 0.88）；只動買點，60 低仍原尺寸
_NAV_BUY_ARROW_H_MULT = 1.68  # 1.12 * 1.5
_NAV_BUY_ARROW_HW = 1.05  # 略收寬，避免右緣看起來「單一巨箭」
# 買點紅框：跟同色「60低」藍箭分開；手機縮圖要夠粗才看得出
_NAV_BUY_ARROW_EDGE = "#C62828"
_NAV_BUY_ARROW_EDGE_W = 2.05
# 同一段剛離零帶：第一根維持清楚；後續再淡仍可辨（不是刪箭、不改 leave_zero 公式）
# 對質：同帶首根 h5 贏後續／全畫現況 → 再淡後續呈現（buy_arrow_quant）；不准改公式
_NAV_BUY_ARROW_ALPHA_FIRST = 1.0
_NAV_BUY_ARROW_ALPHA_FOLLOW = 0.42
_NAV_BUY_ARROW_EDGE_ALPHA_FOLLOW = 0.72  # 紅框略濃於本體，縮圖仍看得出同種記號
# 後續箭略矮，首根視覺主位（仍同種藍▲紅框）
_NAV_BUY_ARROW_FOLLOW_H_MULT = 0.82


def _nav_buy_arrow_alphas(buy_is) -> dict:
    """可見窗內買點 index → (face_alpha, edge_alpha)。

    同一段＝連續交易日柱（index 差 1）；每段第一根清楚，後面淡。
    """
    out: dict = {}
    if not buy_is:
        return out
    idxs: list = []
    for i in buy_is:
        try:
            idxs.append(int(i))
        except (TypeError, ValueError):
            continue
    if not idxs:
        return out
    idxs = sorted(set(idxs))
    prev = None
    for ii in idxs:
        if prev is None or ii - prev > 1:
            out[ii] = (_NAV_BUY_ARROW_ALPHA_FIRST, _NAV_BUY_ARROW_ALPHA_FIRST)
        else:
            out[ii] = (_NAV_BUY_ARROW_ALPHA_FOLLOW, _NAV_BUY_ARROW_EDGE_ALPHA_FOLLOW)
        prev = ii
    return out


def _nav_legend_key(kind: str, marker: str, *, ms: float = 12.0, hollow: bool = False,
                    alpha: float = 1.0):
    if kind == "ghost":
        face = _NAV_GHOST[1]
    else:
        face = _NAV_TONE[kind][1] if kind in _NAV_TONE else "#546e7a"
    if hollow:
        return Line2D(
            [], [], linestyle="none", marker=marker, markerfacecolor="none",
            markeredgecolor=face, markeredgewidth=1.2, markersize=ms, alpha=alpha,
        )
    return Line2D(
        [], [], linestyle="none", marker=marker, markerfacecolor=face,
        markeredgecolor=face, markeredgewidth=0.0, markersize=ms, alpha=alpha,
    )


def _draw_nav_legend(ax1, *, zone_mode: bool = False, panel: bool = False, dock: bool = False, drop_ma: bool = False) -> None:
    """圖例。預設在座標軸上方（bbox 底邊 > 1），不准壓進 K 區。

    zone_mode＝大量區；panel＝畫在獨立標題列內（跟股票介紹同一塊，不准跟 K 之間留大空白）。
    """
    ms_z = 14 if panel else (11 if zone_mode else 10)
    if panel and drop_ma:
        ms_z = 9.2  # 大量區圖標＝原 16px 的 70%
    row1 = [
        (_nav_legend_key("h20", "v", ms=ms_z + 2), "20高"),
        (_nav_legend_key("h20_leave", "v", ms=ms_z + 2), "20高脫離"),
        (_nav_legend_key("l20", "^", ms=ms_z + 2), "20低（紅箭頭代理）"),
        (_nav_legend_key("l20_leave", "^", ms=ms_z + 2), "20低脫離"),
        (_nav_legend_key("l60", "^", ms=ms_z + 2), "60低（紅箭頭代理）"),
        (_nav_legend_key("h20_near", "v", ms=ms_z, hollow=True), "接近高（空心）"),
        (_nav_legend_key("l20_near", "^", ms=ms_z, hollow=True), "接近低（空心）"),
        (_nav_legend_key("ghost", "^", ms=ms_z, alpha=0.45), "殘影（仍貼）"),
    ]
    row2 = [
        (Line2D([], [], linestyle="none", marker="^", markerfacecolor=_NAV_SIG["vol_a"],
                markeredgecolor=_NAV_SIG["vol_a"], markeredgewidth=0.0, markersize=ms_z + 2), "量能異常"),
        (Line2D([], [], linestyle="none", marker="^", markerfacecolor=_NAV_SIG["warn"],
                markeredgecolor=_NAV_SIG["warn"], markeredgewidth=0.0, markersize=ms_z + 2), "警告"),
        (patches.Patch(facecolor=_NAV_SIG["warn_band"], edgecolor="#e57373", linewidth=0.6), "警告底"),
        (Line2D([], [], linestyle="none", marker="^", markerfacecolor=_NAV_SIG["vol_low"],
                markeredgecolor=_NAV_SIG["vol_low"], markeredgewidth=0.0, markersize=ms_z + 2), "月波動低"),
        (patches.Patch(facecolor=_NAV_SIG["vol_low_band"], edgecolor="#64b5f6", linewidth=0.6), "月波動低底"),
        # 買點＝藍三角＋紅框（跟 60 低純藍三角分開）；圖例邊線再粗，手機才分得清
        (Line2D([], [], linestyle="none", marker="^", markerfacecolor=_NAV_TRADE_BUY,
                markeredgecolor=_NAV_BUY_ARROW_EDGE, markeredgewidth=2.85, markersize=ms_z + 3), "買點↑首清楚／續淡"),
        (Line2D([], [], linestyle="none", marker="v", markerfacecolor=_NAV_TRADE_SELL,
                markeredgecolor=_NAV_TRADE_SELL, markeredgewidth=0.0, markersize=ms_z + 2), "賣點↓橙"),
        # 止穩＝綠松石菱形（觀察，不是買訊；跟藍▲紅框／純藍▲60低分開）
        (Line2D([], [], linestyle="none", marker="D", markerfacecolor="#00695C",
                markeredgecolor="#26A69A", markeredgewidth=1.4, markersize=ms_z + 1), "止穩◆觀察"),
        # 外資升級／確認＝琥珀橘六角（測試版觀察／預警；不是買訊；異於止穩◆）
        (Line2D([], [], linestyle="none", marker="h", markerfacecolor="#E65100",
                markeredgecolor="#FF8F00", markeredgewidth=1.5, markersize=ms_z + 2), "橘六角觀察（外資預警・還在測試）"),
    ]
    row3 = [
        (Line2D([], [], color="#f9a825", lw=2.6 if panel else 2.25), "SMA(20)"),
        (Line2D([], [], color="#f48fb1", lw=2.1 if panel else 1.75), "季高點線"),
        (Line2D([], [], color="#81c784", lw=2.1 if panel else 1.75), "季低點線"),
        (Line2D([], [], color="#f8bbd0", lw=1.45 if panel else 1.15, linestyle="--"), "月高點線"),
        (Line2D([], [], color="#80deea", lw=1.45 if panel else 1.15, linestyle="--"), "月低點線"),
    ]
    kw = dict(
        loc="upper left" if panel else "lower left",
        handlelength=1.25 if panel else 1.05,
        handletextpad=0.32 if panel else 0.28,
        columnspacing=0.58 if panel else (0.48 if zone_mode else 0.65),
        borderpad=0.22 if panel else (0.22 if zone_mode else 0.28),
        labelspacing=0.10 if panel else (0.10 if zone_mode else 0.16),
        framealpha=0.97,
        facecolor="#f3f6f9",
        edgecolor="#90a4ae",
        prop=_fp(10.0 if panel else (9.0 if zone_mode else 8.0), "bold"),
    )
    if dock:
        kw["frameon"] = False
        kw["facecolor"] = "none"
        kw["edgecolor"] = "none"
        kw["framealpha"] = 0.0
        kw["labelcolor"] = "#CBD5E1"
        kw["loc"] = "center left"
        kw["prop"] = _fp(7.0, "bold")
        kw["columnspacing"] = 1.05
        packed = list(row1) + list(row2) + list(row3)
        half = (len(packed) + 1) // 2
        bands = (
            (packed[:half], 0.72, half),
            (packed[half:], 0.26, max(len(packed) - half, 1)),
        )
        kw["prop"] = _fp(6.2, "bold")
        kw["columnspacing"] = 0.48
        for i, (row, y, ncol) in enumerate(bands):
            band_kw = dict(kw)
            if i == 1:
                band_kw["columnspacing"] = 1.25
                band_kw["handletextpad"] = 0.62
            leg = ax1.legend(
                [h for h, _ in row], [t for _, t in row],
                bbox_to_anchor=(0.0, y), ncol=ncol, **band_kw,
            )
            leg.set_zorder(10)
            leg.set_clip_on(True)
            if i < len(bands) - 1:
                ax1.add_artist(leg)
        return
    if getattr(ax1, "_wayne_slate", False) and not panel:
        kw["facecolor"] = "#1E293B"
        kw["edgecolor"] = "#334155"
        kw["frameon"] = False
        kw["framealpha"] = 0.0
        kw["labelcolor"] = "#CBD5E1"
        rows = (
            (list(row1) + list(row2[:4]), 1.08, 12),
            (list(row3) + list(row2[4:]), 1.02, 10),
        )
        for i, (row, y, ncol) in enumerate(rows):
            leg = ax1.legend(
                [h for h, _ in row], [t for _, t in row],
                bbox_to_anchor=(0.0, y), ncol=ncol, **kw,
            )
            leg.set_zorder(10)
            if i < len(rows) - 1:
                ax1.add_artist(leg)
        return
    if panel:
        kw["frameon"] = False
        kw["facecolor"] = "none"
        kw["edgecolor"] = "none"
        # 量能列最右兩顆（止穩◆／橘六角）跟均線同一整列，不准斷行。
        # 均線列舊錨 0.34。這一列頂緣貼在三角形列下方的空白裡（0.18），上下都留空隙。
        row2_main = row2[:7]
        row3_ext = list(row3) + list(row2[7:])
        # (handles, labels, x, y, ncol) ncol＝項數，整列一行
        kw["loc"] = "center left"
        kw["prop"] = _fp(6.6, "bold")
        kw["columnspacing"] = 0.72
        kw["labelspacing"] = 0.8
        if drop_ma:
            line_row = [it for it in row3 if "SMA" not in str(it[1])]
            panel_rows = (
                (list(row1), 0.0, 0.90, len(row1)),
                (list(row2[:6]), 0.0, 0.66, 6),
                (list(row2[6:]), 0.0, 0.40, max(len(row2[6:]), 1)),
                (line_row, 0.0, 0.14, max(len(line_row), 1)),
            )
        else:
            panel_rows = (
                (list(row1), 0.0, 0.84, len(row1)),
                (list(row2[:6]), 0.0, 0.58, 6),
                (list(row2[6:]), 0.0, 0.34, max(len(row2[6:]), 1)),
                (list(row3), 0.0, 0.12, len(row3)),
            )
        artists = []
        for row, x, y, ncol in panel_rows:
            row_kw = dict(kw)
            labels = [t for _, t in row]
            if any(k in lab for lab in labels for k in ("賣點", "止穩", "橘六角")):
                row_kw["columnspacing"] = 1.85
                row_kw["handletextpad"] = 0.7
            leg = ax1.legend(
                [h for h, _ in row], [t for _, t in row],
                bbox_to_anchor=(x, y), ncol=ncol, **row_kw,
            )
            leg.set_zorder(10)
            artists.append(leg)
        for leg in artists[:-1]:
            ax1.add_artist(leg)
        return
    if zone_mode:
        rows = (
            (row1, 1.095, 8),
            (row2, 1.055, 9),
            (row3, 1.015, 5),
        )
    else:
        rows = (
            (row1, 1.168, 8),
            (row2, 1.100, 9),
            (row3, 1.032, 5),
        )
    for i, (row, y, ncol) in enumerate(rows):
        leg = ax1.legend(
            [h for h, _ in row], [t for _, t in row],
            bbox_to_anchor=(0.0, y), ncol=ncol, **kw,
        )
        leg.set_zorder(10)
        if i < len(rows) - 1:
            ax1.add_artist(leg)


def _set_staggered_month_ticks(
    ax,
    months: list,
    mpos: list,
    *,
    compact: bool = False,
    allow_stagger: bool = True,
    tick_color: str = "#37474f",
) -> None:
    """月份標：預設單排；只有會互壓的那幾個才下移，其餘保持同一排。

    allow_stagger=False（大量區腳註佔下排）：互壓時丟掉較早／月標，不准 10/22 掉到「／殘影」上。
    """
    from matplotlib.transforms import blended_transform_factory

    ax.set_xticks(list(mpos))
    ax.set_xticklabels([])  # 自畫，避免預設擠成互壓
    ax.tick_params(axis="x", pad=1.0, length=3.5)
    if not months or not mpos:
        return
    trans = blended_transform_factory(ax.transData, ax.transAxes)
    fp = _fp(7.5 if compact else 8.5)
    y_near, y_far = (-0.055, -0.155) if compact else (-0.07, -0.20)
    try:
        x0, x1 = ax.get_xlim()
        span = float(x1 - x0) if x1 > x0 else float(max(mpos) - min(mpos) + 1)
    except Exception:
        span = float(max(mpos) - min(mpos) + 1) if mpos else 1.0
    span = max(span, 1.0)
    # 全形月標字寬估軸寬 1.2%（略鬆）；半寬相加 ≥ 間距＝會壓
    char_data = span * (0.011 if compact else 0.012)

    def _half_w(lab: str) -> float:
        return 0.5 * char_data * max(len(str(lab)), 4)

    def _overlap(i: int, j: int) -> bool:
        gap = abs(float(mpos[i]) - float(mpos[j]))
        return gap < (_half_w(months[i]) + _half_w(months[j]))

    def _keep_priority(i: int) -> tuple:
        lab = str(months[i])
        # 尾日 mm/dd > 其他 mm/dd > 月標
        is_day = "/" in lab
        return (0 if is_day else 1, -float(mpos[i]))

    # 逐顆放：能跟已在近排的不互壓就近排；否則下排（或丟較低優先）。
    row: list[Optional[int]] = []
    keep: list[bool] = []
    for i in range(len(mpos)):
        place = 0
        conflict_j: Optional[int] = None
        for j in range(i):
            if not keep[j] or row[j] != 0:
                continue
            if _overlap(i, j):
                conflict_j = j
                place = 1
                break
        if conflict_j is not None and not allow_stagger:
            # 留優先高的；另一個丟掉（寧可少刻，不准雙排壓腳註）
            if _keep_priority(i) < _keep_priority(conflict_j):
                keep[conflict_j] = False
                place = 0
                keep.append(True)
            else:
                keep.append(False)
            row.append(place)
            continue
        keep.append(True)
        row.append(place)

    for i, (x, lab) in enumerate(zip(mpos, months)):
        if not keep[i]:
            continue
        y = y_far if (allow_stagger and row[i]) else y_near
        ax.text(
            float(x), y, str(lab),
            transform=trans, ha="center", va="top",
            fontproperties=fp, color=tick_color, clip_on=False, zorder=5,
        )


def _nav_tone(kind: str, y: float, h20: float, l20: float) -> str:
    light, dark = _NAV_TONE[kind]
    same_hue = (kind[0] == "h" and y >= h20) or (kind[0] == "l" and y <= l20)
    return dark if same_hue else light


def _lerp_hex(a, b, t: float):
    ar, ag, ab = mcolors.to_rgb(a)
    br, bg, bb = mcolors.to_rgb(b)
    t = 0.0 if t < 0 else 1.0 if t > 1 else t
    return (ar + (br - ar) * t, ag + (bg - ag) * t, ab + (bb - ab) * t)


def _nav_arrow(
    ax,
    y_tip,
    x,
    *,
    down: bool,
    face: str,
    arrow_h: float,
    hw=0.70,
    z=7,
    alpha=1.0,
    hollow=False,
    ink=None,
    edge: Optional[str] = None,
    edgewidth: float = 0.0,
    edge_alpha: Optional[float] = None,
):
    """短粗箭頭（寬頭＋短柄）：遠看是標示，不會跟 K 棒糊成一排直棍。

    edge／edgewidth＝外框（買點用紅細框，跟 60 低藍箭分開）。
    edge_alpha＝後續淡買點時紅框略濃於本體，仍一眼同種記號。
    """
    tip_ink = ink or face
    head_h = arrow_h * 0.70
    shaft_h = arrow_h * 0.30
    sw = hw * 0.20
    s = 1.0 if down else -1.0
    head_y = y_tip + s * head_h
    tail_y = head_y + s * shaft_h
    verts = [
        (x, y_tip),
        (x + hw, head_y),
        (x + sw, head_y),
        (x + sw, tail_y),
        (x - sw, tail_y),
        (x - sw, head_y),
        (x - hw, head_y),
    ]
    if hollow:
        ec, lw = tip_ink, 1.2
    elif edge and edgewidth > 0:
        ec, lw = edge, float(edgewidth)
    else:
        ec, lw = tip_ink, 0.0
    ea = float(edge_alpha) if edge_alpha is not None else float(alpha)
    # 本體與紅框透明度不同時分兩層畫，避免淡到紅框糊掉
    if (
        (not hollow)
        and edge
        and edgewidth > 0
        and abs(ea - float(alpha)) > 1e-6
    ):
        ax.add_patch(
            patches.Polygon(
                verts,
                closed=True,
                facecolor=tip_ink,
                edgecolor="none",
                linewidth=0.0,
                joinstyle="miter",
                alpha=float(alpha),
                zorder=z,
                clip_on=False,
            )
        )
        ax.add_patch(
            patches.Polygon(
                verts,
                closed=True,
                facecolor="none",
                edgecolor=ec,
                linewidth=lw,
                joinstyle="miter",
                alpha=ea,
                zorder=z + 0.01,
                clip_on=False,
            )
        )
        return
    ax.add_patch(
        patches.Polygon(
            verts,
            closed=True,
            facecolor="none" if hollow else tip_ink,
            edgecolor=ec,
            linewidth=lw,
            joinstyle="miter",
            alpha=alpha,
            zorder=z,
            clip_on=False,
        )
    )


def _sig_arrow(ax, x, y, face: str, edge: str, scale: float = 1.0, z=6):
    """量能列小三角，不要拉成直條。"""
    del edge
    h = 0.22 * scale
    hw = 0.28 * scale
    verts = [
        (x, y + h * 0.55),
        (x + hw, y - h * 0.45),
        (x - hw, y - h * 0.45),
    ]
    ax.add_patch(
        patches.Polygon(
            verts,
            closed=True,
            facecolor=face,
            edgecolor=face,
            linewidth=0.0,
            joinstyle="miter",
            zorder=z,
            clip_on=False,
        )
    )



NAV_KIND_LABEL = {
    "h20": "20高",
    "h20_near": "接近20高",
    "h20_leave": "20高脫離",
    "l20": "20低",
    "l20_near": "接近20低",
    "l20_leave": "20低脫離",
    "l60": "60低",
    "vol_a": "量能異常",
    "warn": "警告",
    "vol_low": "月波動低",
}


def compute_nav_overlay(work: pd.DataFrame) -> dict:
    """跟導航圖同一套：價格列 20 高／低／脫離／60低；量能列量能異常／警告／月波動低。"""
    n = len(work)
    halt = work["is_halt"].fillna(False).astype(bool) if "is_halt" in work.columns else pd.Series([False] * n)
    hi_s = work["high"].where(~halt)
    lo_s = work["low"].where(~halt)
    cl_s = work["close"].where(~halt)
    h20 = float(hi_s.tail(20).max()) if n else 0.0
    l20 = float(lo_s.tail(20).min()) if n else 0.0
    h60 = float(hi_s.tail(60).max()) if n else 0.0
    l60 = float(lo_s.tail(60).min()) if n else 0.0
    frame = work.copy()
    frame["ma20"] = cl_s.rolling(20, min_periods=1).mean()
    frame["vol_ma"] = frame["volume"].where(~halt).rolling(20, min_periods=1).mean()
    tr = (frame["high"] - frame["low"]).where(~halt)
    frame["atr20"] = tr.rolling(20, min_periods=5).mean()
    from decision_card_signals import candle_up_taiwan

    candle_up = []
    for i in range(n):
        prev_c = float(frame["close"].iloc[i - 1]) if i else None
        candle_up.append(
            candle_up_taiwan(float(frame["close"].iloc[i]), prev_c, float(frame["open"].iloc[i]))
        )
    was_20h = was_20l = was_60l = was_near_h = was_near_l = False
    last_dn_i = last_up_i = -9
    price: list = []
    vol: list = []
    ma20 = []
    for i in range(n):
        ma_i = frame["ma20"].iloc[i]
        try:
            ma20.append(None if ma_i != ma_i else round(float(ma_i), 4))
        except (TypeError, ValueError):
            ma20.append(None)
        if bool(halt.iloc[i]):
            continue
        op, cl = float(frame["open"].iloc[i]), float(frame["close"].iloc[i])
        hi, lo = float(frame["high"].iloc[i]), float(frame["low"].iloc[i])
        wick_h20 = float(hi_s.iloc[max(0, i - 19) : i + 1].max())
        wick_l20 = float(lo_s.iloc[max(0, i - 19) : i + 1].min())
        close_h20 = float(cl_s.iloc[max(0, i - 19) : i + 1].max())
        close_l20 = float(cl_s.iloc[max(0, i - 19) : i + 1].min())
        wick_l60 = float(lo_s.iloc[max(0, i - 59) : i + 1].min())
        ma20_i = float(frame["ma20"].iloc[i] or 0)
        bias_i = ((cl - ma20_i) / ma20_i * 100.0) if ma20_i else 0.0
        hh, ll = close_h20, close_l20
        rsv = ((cl - ll) / (hh - ll) * 100.0) if hh > ll else 50.0
        is_20h = hi >= wick_h20 * 0.999 or cl >= close_h20 * 0.998
        is_20l = lo <= wick_l20 * 1.001 or cl <= close_l20 * 1.002
        is_60l = lo <= wick_l60 * 1.001
        leave_h = was_20h and not is_20h
        leave_l = was_20l and not is_20l
        vol_a = float(frame["volume"].iloc[i] or 0) >= float(frame["vol_ma"].iloc[i] or 1) * 2.0
        atr = float(frame["atr20"].iloc[i] or 0)
        vol_low = bool(cl > 0 and atr / cl < 0.018)
        warn = rsv >= 80 or bias_i >= 8.0 or cl >= close_h20 * 0.99
        near_h = not is_20h and hi >= wick_h20 * 0.985
        near_l = not is_20l and lo <= wick_l20 * 1.015
        dn_pick = None
        if is_20h and not was_20h:
            dn_pick = ("h20", False, hi)
        elif leave_h:
            dn_pick = ("h20_leave", False, hi)
        elif near_h and not was_near_h:
            dn_pick = ("h20_near", True, hi)
        up_pick = None
        if is_60l and not was_60l:
            up_pick = ("l60", False, lo)
        elif is_20l and not was_20l:
            up_pick = ("l20", False, lo)
        elif leave_l:
            up_pick = ("l20_leave", False, lo)
        elif near_l and not was_near_l:
            up_pick = ("l20_near", True, lo)
        if dn_pick and dn_pick[0] in ("h20_near", "h20_leave") and i - last_dn_i < 2:
            dn_pick = None
        if up_pick and up_pick[0] in ("l20_near", "l20_leave") and i - last_up_i < 2:
            up_pick = None
        if dn_pick:
            kind, hollow, px = dn_pick
            price.append({"i": i, "kind": kind, "hollow": hollow, "px": round(float(px), 4), "dir": "down"})
            last_dn_i = i
        if up_pick:
            kind, hollow, px = up_pick
            price.append({"i": i, "kind": kind, "hollow": hollow, "px": round(float(px), 4), "dir": "up"})
            last_up_i = i
        if vol_low:
            vol.append({"i": i, "kind": "vol_low"})
        if warn:
            vol.append({"i": i, "kind": "warn"})
        if vol_a:
            vol.append({"i": i, "kind": "vol_a"})
        was_20h, was_20l, was_60l = is_20h, is_20l, is_60l
        was_near_h, was_near_l = near_h, near_l
    return {
        "h20": round(h20, 4),
        "l20": round(l20, 4),
        "h60": round(h60, 4),
        "l60": round(l60, 4),
        "ma20": ma20,
        "up": candle_up,
        "price": price,
        "vol": vol,
        "labels": dict(NAV_KIND_LABEL),
    }


def nav_overlay_from_bars(bars: list) -> dict:
    """給 /k/ 日K用：同一套高低箭頭，不重算決策卡。"""
    if not bars:
        return {}
    rows = []
    for b in bars:
        d = str(b.get("t") or "").replace("-", "")[:8]
        try:
            o, h, l, c = float(b["o"]), float(b["h"]), float(b["l"]), float(b["c"])
            v = float(b.get("v") or 0)
        except (TypeError, ValueError, KeyError):
            continue
        if len(d) != 8 or not d.isdigit() or c <= 0:
            continue
        rows.append(
            {
                "date": d,
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": v,
                "is_halt": False,
            }
        )
    if not rows:
        return {}
    work = _nav_work_or_none(pd.DataFrame(rows), already_normalized=True)
    if work is None:
        return {}
    return compute_nav_overlay(work)


def _nav_work_or_none(df: pd.DataFrame, already_normalized: bool = False):
    """整理 180 日 OHLC；沒有可畫的列就回 None。

    開市日軸對齊只在畫導航圖時做（draw_from_ohlc），這裡不改長度，
    免得 /k/ overlay 與合成 weekday 測資被國定假切短。
    """
    if df is None or getattr(df, "empty", True):
        return None
    if already_normalized or "is_halt" in df.columns:
        work = df.copy()
    else:
        work, _notes = normalize_ohlc(df.copy(), db_path=None)
    try:
        from live_quote import sanitize_ohlc_frame

        work = sanitize_ohlc_frame(work)
    except Exception:
        pass
    work["date"] = work["date"].astype(str).str.replace("-", "", regex=False).str[:8]
    work["dt"] = pd.to_datetime(work["date"].astype(str), format="%Y%m%d", errors="coerce")
    if work["dt"].isna().all():
        work["dt"] = pd.to_datetime(work["date"].astype(str), errors="coerce")
    work = work.dropna(subset=["dt"]).reset_index(drop=True)
    if work.empty:
        return None
    # 左舊右新：興櫃 load 是 DESC，沒排好底軸日期會跟 K／量對錯位
    work = work.sort_values("dt", kind="mergesort").reset_index(drop=True)
    if "is_halt" not in work.columns:
        work["is_halt"] = False
    return work


def _maybe_lab_lookup_marks(
    ax=None,
    work=None,
    xs=None,
    *,
    chart_kind: str = "",
    card: Optional[dict] = None,
) -> bool:
    """LAB-ONLY 查股記號延伸點（預設 no-op）。

    過閘後才可能畫 LAB_BUY_W3_START／REL_HIGH_SELL；預設旗標關＋phone_sync=blocked
    永不改現況藍▲／橙▼。見 phone_lookup_mark_hook_map.md；不准改 leave_zero。
    """
    try:
        from scripts.decade_lab_lookup_mark_flags import maybe_paint_lab_lookup_marks

        return bool(
            maybe_paint_lab_lookup_marks(
                ax, work, xs, chart_kind=str(chart_kind or ""), card=card
            )
        )
    except Exception:
        return False


def _nav_trade_marks(work: pd.DataFrame, card: Optional[dict] = None):
    """進出標：買＝可見窗內 leave_zero 或 ma60_lower 確認且過排除層；賣＝最後一根直接減碼。

    導航圖／大量區／壓力區／查股高低卡共用。藍▲紅框＝進場買訊（leave_zero 與
    過 ma60_lower 確認的紅箭頭代理並列）；未確認低點首觸不畫買箭；還在零不畫買箭。
    排除層與勝率買點／剛脫離零名單同一套（結構破底／鎖跌停／量縮等）。
    有卡時最後一根另對齊 buy_verdict／entry_stage／just_left（watch／no 清最後）；
    卡加進來的最後一根仍要過排除層，不准圖上畫、名單卻濾掉。
    """
    n = 0 if work is None else len(work)
    buy_is: list = []
    sell_i = None
    if n < 2:
        return buy_is, sell_i
    try:
        from buy_exclude import paint_buy_entry_indices

        buy_is = [int(i) for i in paint_buy_entry_indices(work)]
    except Exception:
        try:
            from buy_exclude import paint_leave_zero_indices

            buy_is = [int(i) for i in paint_leave_zero_indices(work)]
        except Exception:
            try:
                from decision_card_signals import leave_zero_bar_indices

                buy_is = [int(i) for i in leave_zero_bar_indices(work)]
            except Exception:
                buy_is = []
    if buy_is and "is_halt" in work.columns:
        halt = work["is_halt"].fillna(False).astype(bool)
        buy_is = [i for i in buy_is if 0 <= i < n and not bool(halt.iloc[i])]
    if card:
        if str(card.get("sell_action") or "") == "直接減碼":
            sell_i = n - 1
        verdict = str(card.get("buy_verdict") or "")
        entry = str(card.get("entry_stage") or "")
        last = n - 1
        if entry == "watch" or verdict in ("watch", "no"):
            buy_is = [i for i in buy_is if i != last]
        elif verdict == "buy" or (
            verdict not in ("watch", "no")
            and str(card.get("relative_buy_kind") or "") == "just_left"
        ):
            if last not in buy_is:
                buy_is.append(last)
                buy_is.sort()
    if sell_i is not None:
        buy_is = [i for i in buy_is if i != sell_i]
    # 卡或賣點邏輯之後再濾一次，保證畫標＝推薦排除同源
    if buy_is:
        try:
            from buy_exclude import should_exclude_buy

            buy_is = [
                i
                for i in buy_is
                if 0 <= int(i) < n and not should_exclude_buy(work, int(i))
            ]
        except Exception:
            pass
    return buy_is, sell_i


def _paint_nav_buy_arrows(
    ax1,
    work: pd.DataFrame,
    buy_is,
    xs,
    *,
    arrow_h: float,
    arrow_gap: float,
    span: float,
    occupy: Optional[dict] = None,
) -> bool:
    """在多根買點柱畫藍▲紅框。導航／大量區共用。有畫回 True。

    同一段剛離零帶第一根清楚、後續再淡略矮（語意＝還在買點帶也能買；不改公式）。
    """
    if ax1 is None or not buy_is:
        return False
    buy_h = arrow_h * _NAV_BUY_ARROW_H_MULT
    buy_hw = _NAV_BUY_ARROW_HW
    tips = []
    idxs = []
    for i in buy_is:
        try:
            ii = int(i)
        except (TypeError, ValueError):
            continue
        if ii < 0 or ii >= len(work):
            continue
        tip = float(work["low"].iloc[ii]) - arrow_gap
        tips.append(tip)
        idxs.append(ii)
    if not tips:
        return False
    alphas = _nav_buy_arrow_alphas(idxs)
    # 先留底邊空間再畫，不准切箭
    y0, y1 = ax1.get_ylim()
    ax1.set_ylim(min(y0, min(tips) - buy_h - span * 0.02), y1)
    for ii, tip in zip(idxs, tips):
        face_a, edge_a = alphas.get(
            ii, (_NAV_BUY_ARROW_ALPHA_FIRST, _NAV_BUY_ARROW_ALPHA_FIRST)
        )
        is_follow = float(face_a) < float(_NAV_BUY_ARROW_ALPHA_FIRST) - 1e-9
        h_i = buy_h * (_NAV_BUY_ARROW_FOLLOW_H_MULT if is_follow else 1.0)
        _nav_arrow(
            ax1,
            tip,
            xs[ii],
            down=False,
            face=_NAV_TRADE_BUY,
            ink=_NAV_TRADE_BUY,
            arrow_h=h_i,
            hw=buy_hw,
            z=8,
            alpha=float(face_a),
            edge=_NAV_BUY_ARROW_EDGE,
            edgewidth=_NAV_BUY_ARROW_EDGE_W,
            edge_alpha=float(edge_a),
        )
        if occupy is not None:
            # 只記箭尾，藍▲紅框位置不動
            _note_mark_floor(occupy, ii, float(tip) - float(h_i))
    return True


# 六角上緣與同柱已佔用底（上箭尾／止穩）的淨空。縮圖縮小後仍要分得開。
_FOREIGN_OBSERVE_CLEAR_SPAN = 0.090


def _foreign_observe_anchor(
    low: float,
    *,
    arrow_gap: float,
    span: float,
    blocked_y: Optional[float] = None,
) -> float:
    """外資六角中心。沒有別的標就維持原位；同柱已有上箭／止穩就整顆排到其下，不准疊同一點。"""
    mark_r = max(float(span) * 0.028, 0.01)
    default = float(low) - float(arrow_gap) * 2.15
    if blocked_y is None:
        return default
    clear = max(float(span) * _FOREIGN_OBSERVE_CLEAR_SPAN, mark_r * 2.6)
    below = float(blocked_y) - mark_r - clear
    return min(default, below)


def _note_mark_floor(occupy: dict, idx: int, y: float) -> None:
    """同柱已畫標記的最低 y（箭尾／菱形底）。外資六角要排在這之下。"""
    prev = occupy.get(int(idx))
    y = float(y)
    occupy[int(idx)] = y if prev is None else min(float(prev), y)


def _paint_foreign_sell_observe_marks(
    ax1,
    work: pd.DataFrame,
    idxs,
    xs,
    *,
    arrow_gap: float,
    span: float,
    occupy: Optional[dict] = None,
) -> bool:
    """查股／大量區：外資升級／確認「觀察」六角標（測試版；永遠不是買訊）。

    視覺＝琥珀橘六角形＋「觀察」字；異於藍▲紅框、止穩◆。
    規則／命中在 foreign_sell_display；不准併入 _nav_trade_marks／買訊路徑。
    同柱若已有上箭／止穩，六角整顆改排到其下方，縮圖也要分得開。
    """
    if ax1 is None or work is None or getattr(work, "empty", True):
        return False
    n = len(work)
    paint_idxs = [int(i) for i in (idxs or []) if 0 <= int(i) < n]
    if not paint_idxs:
        return False
    try:
        from foreign_sell_display import (
            OBSERVE_EDGE,
            OBSERVE_FACE,
            OBSERVE_LABEL,
            OBSERVE_MARKER,
        )
    except Exception:
        OBSERVE_FACE, OBSERVE_EDGE, OBSERVE_LABEL, OBSERVE_MARKER = (
            "#E65100",
            "#FF8F00",
            "觀察",
            "h",
        )
    tip_ys = []
    mark_r = max(span * 0.028, 0.01)
    for ii in paint_idxs:
        blocked = None if not occupy else occupy.get(int(ii))
        tip_ys.append(
            _foreign_observe_anchor(
                float(work["low"].iloc[ii]),
                arrow_gap=arrow_gap,
                span=span,
                blocked_y=blocked,
            )
        )
    y0, y1 = ax1.get_ylim()
    ax1.set_ylim(min(y0, min(tip_ys) - mark_r * 3.2 - span * 0.01), y1)
    painted = False
    for ii, tip in zip(paint_idxs, tip_ys):
        x = float(xs[ii])
        ax1.scatter(
            [x],
            [tip],
            marker=OBSERVE_MARKER,
            s=110,
            c=OBSERVE_FACE,
            edgecolors=OBSERVE_EDGE,
            linewidths=1.7,
            zorder=9,
            clip_on=False,
        )
        ax1.text(
            x,
            tip - mark_r * 1.55,
            OBSERVE_LABEL,
            ha="center",
            va="top",
            fontproperties=_fp(7.5, "bold"),
            color=OBSERVE_FACE,
            zorder=9,
            clip_on=False,
        )
        painted = True
    return painted


def _paint_stabilize_marks(
    ax1,
    work: pd.DataFrame,
    idxs,
    xs,
    *,
    arrow_gap: float,
    span: float,
    signal_work: Optional[pd.DataFrame] = None,
    occupy: Optional[dict] = None,
) -> bool:
    """查股／導航／大量區：畫「止穩」菱形觀察標（永遠不是買訊）。

    視覺＝綠松石菱形＋「止穩」字，與藍▲紅框買訊、純藍▲60低分開。
    規則在 stabilize_watch；不准併入 _nav_trade_marks。
    """
    if ax1 is None or work is None or getattr(work, "empty", True):
        return False
    n = len(work)
    paint_idxs: list = []
    src = signal_work if signal_work is not None and not getattr(signal_work, "empty", True) else work
    if idxs is None:
        try:
            from stabilize_watch import stabilize_bar_indices

            src_idxs = stabilize_bar_indices(src)
        except Exception:
            src_idxs = []
        if signal_work is not None and src_idxs:
            date_to_i = {str(work["date"].iloc[i]): i for i in range(n)}
            for si in src_idxs:
                try:
                    d = str(src["date"].iloc[int(si)])
                except Exception:
                    continue
                wi = date_to_i.get(d)
                if wi is not None:
                    paint_idxs.append(int(wi))
        else:
            paint_idxs = [int(i) for i in src_idxs if 0 <= int(i) < n]
    else:
        paint_idxs = [int(i) for i in idxs if 0 <= int(i) < n]
    if not paint_idxs:
        return False
    try:
        from stabilize_watch import STABILIZE_EDGE, STABILIZE_FACE, STABILIZE_LABEL
    except Exception:
        STABILIZE_FACE, STABILIZE_EDGE, STABILIZE_LABEL = "#00695C", "#26A69A", "止穩"
    tip_ys = []
    for ii in paint_idxs:
        tip_ys.append(float(work["low"].iloc[ii]) - arrow_gap * 1.35)
    y0, y1 = ax1.get_ylim()
    mark_r = max(span * 0.028, 0.01)
    ax1.set_ylim(min(y0, min(tip_ys) - mark_r * 3.2 - span * 0.01), y1)
    painted = False
    for ii, tip in zip(paint_idxs, tip_ys):
        x = float(xs[ii])
        ax1.scatter(
            [x],
            [tip],
            marker="D",
            s=88,
            c=STABILIZE_FACE,
            edgecolors=STABILIZE_EDGE,
            linewidths=1.6,
            zorder=9,
            clip_on=False,
        )
        ax1.text(
            x,
            tip - mark_r * 1.55,
            STABILIZE_LABEL,
            ha="center",
            va="top",
            fontproperties=_fp(7.5, "bold"),
            color=STABILIZE_FACE,
            zorder=9,
            clip_on=False,
        )
        if occupy is not None:
            _note_mark_floor(occupy, ii, float(tip) - float(mark_r))
        painted = True
    return painted


def collect_nav_mark_events(work: pd.DataFrame) -> list:
    """導航／大量共用：依官方柱算出三角／量能訊號事件（含殘影）。

    回傳 list[dict]：date、role（dn/up/ghost_dn/ghost_up/warn/vol_a/vol_low）、
    kind／scale／hollow。同一套公式；大量近窗必須用與導航相同的 180 日序列再依日期對齊，
    不准只在短窗重算（否則同日箭頭對不起來）。
    """
    if work is None or getattr(work, "empty", True):
        return []
    n = len(work)
    halt = (
        work["is_halt"].fillna(False).astype(bool)
        if "is_halt" in work.columns
        else pd.Series(False, index=work.index)
    )
    hi_s = work["high"].where(~halt)
    lo_s = work["low"].where(~halt)
    cl_s = work["close"].where(~halt)
    frame = work.copy()
    frame["ma20"] = cl_s.rolling(20, min_periods=1).mean()
    frame["vol_ma"] = frame["volume"].where(~halt).rolling(20, min_periods=1).mean()
    tr = (frame["high"] - frame["low"]).where(~halt)
    frame["atr20"] = tr.rolling(20, min_periods=5).mean()
    was_20h = was_20l = was_60l = was_near_h = was_near_l = False
    last_dn_i = last_up_i = -9
    out: list = []
    for i in range(n):
        if bool(halt.iloc[i]):
            continue
        d = str(frame["date"].iloc[i])
        cl = float(frame["close"].iloc[i])
        hi = float(frame["high"].iloc[i])
        lo = float(frame["low"].iloc[i])
        wick_h20 = float(hi_s.iloc[max(0, i - 19) : i + 1].max())
        wick_l20 = float(lo_s.iloc[max(0, i - 19) : i + 1].min())
        close_h20 = float(cl_s.iloc[max(0, i - 19) : i + 1].max())
        close_l20 = float(cl_s.iloc[max(0, i - 19) : i + 1].min())
        wick_l60 = float(lo_s.iloc[max(0, i - 59) : i + 1].min())
        ma20_i = float(frame["ma20"].iloc[i] or 0)
        bias_i = ((cl - ma20_i) / ma20_i * 100.0) if ma20_i else 0.0
        hh, ll = close_h20, close_l20
        rsv = ((cl - ll) / (hh - ll) * 100.0) if hh > ll else 50.0
        is_20h = hi >= wick_h20 * 0.999 or cl >= close_h20 * 0.998
        is_20l = lo <= wick_l20 * 1.001 or cl <= close_l20 * 1.002
        is_60l = lo <= wick_l60 * 1.001
        leave_h = was_20h and not is_20h
        leave_l = was_20l and not is_20l
        vol_a = float(frame["volume"].iloc[i] or 0) >= float(frame["vol_ma"].iloc[i] or 1) * 2.0
        atr = float(frame["atr20"].iloc[i] or 0)
        vol_low = bool(cl > 0 and atr / cl < 0.018)
        warn = rsv >= 80 or bias_i >= 8.0 or cl >= close_h20 * 0.99
        near_h = not is_20h and hi >= wick_h20 * 0.985
        near_l = not is_20l and lo <= wick_l20 * 1.015
        dn_pick = None
        if is_20h and not was_20h:
            dn_pick = ("h20", 1.0, False)
        elif leave_h:
            dn_pick = ("h20_leave", 1.06, False)
        elif near_h and not was_near_h:
            dn_pick = ("h20_near", 0.72, True)
        up_pick = None
        if is_60l and not was_60l:
            up_pick = ("l60", 1.06, False)
        elif is_20l and not was_20l:
            up_pick = ("l20", 1.0, False)
        elif leave_l:
            up_pick = ("l20_leave", 1.06, False)
        elif near_l and not was_near_l:
            up_pick = ("l20_near", 0.72, True)
        if dn_pick and dn_pick[0] in ("h20_near", "h20_leave") and i - last_dn_i < 2:
            dn_pick = None
        if up_pick and up_pick[0] in ("l20_near", "l20_leave") and i - last_up_i < 2:
            up_pick = None
        if dn_pick:
            kind, sc, hollow = dn_pick
            out.append(
                {
                    "date": d,
                    "role": "dn",
                    "kind": kind,
                    "scale": sc,
                    "hollow": hollow,
                    "hi": hi,
                    "lo": lo,
                }
            )
            last_dn_i = i
        elif is_20h and was_20h and i - last_dn_i <= 6:
            out.append(
                {
                    "date": d,
                    "role": "ghost_dn",
                    "kind": "ghost",
                    "scale": 0.78,
                    "hollow": False,
                    "hi": hi,
                    "lo": lo,
                }
            )
        if up_pick:
            kind, sc, hollow = up_pick
            out.append(
                {
                    "date": d,
                    "role": "up",
                    "kind": kind,
                    "scale": sc,
                    "hollow": hollow,
                    "hi": hi,
                    "lo": lo,
                }
            )
            last_up_i = i
        elif (is_20l or is_60l) and (was_20l or was_60l) and i - last_up_i <= 6:
            out.append(
                {
                    "date": d,
                    "role": "ghost_up",
                    "kind": "ghost",
                    "scale": 0.78,
                    "hollow": False,
                    "hi": hi,
                    "lo": lo,
                }
            )
        if warn:
            out.append({"date": d, "role": "warn", "kind": "warn"})
        if vol_a:
            out.append({"date": d, "role": "vol_a", "kind": "vol_a"})
        elif vol_low:
            out.append({"date": d, "role": "vol_low", "kind": "vol_low"})
        was_20h, was_20l, was_60l = is_20h, is_20l, is_60l
        was_near_h, was_near_l = near_h, near_l
    return out


def overlay_nav_marks_on_zone(
    ax1,
    ax_sig,
    work: pd.DataFrame,
    *,
    card: Optional[dict] = None,
    draw_legend: bool = True,
    draw_ma20: bool = True,
    signal_work: Optional[pd.DataFrame] = None,
) -> None:
    """在已畫好的大量區 K 上疊導航同一套箭頭／量能訊號／殘影。不准重畫蠟燭、不准當買訊。

    draw_ma20＝False 時略過黃 SMA20（大量區已自畫月線／季線，避免畫兩次）。
    signal_work＝與高低導航同一套 180 日官方柱；有就用它算訊號再依日期對到近窗，
    不准只在短窗重算（同日三角／買點會漂）。
    """
    if work is None or getattr(work, "empty", True) or ax1 is None:
        return
    n = len(work)
    xs = np.arange(n, dtype=float)
    halt = (
        work["is_halt"].fillna(False).astype(bool)
        if "is_halt" in work.columns
        else pd.Series(False, index=work.index)
    )
    hi_s = work["high"].where(~halt)
    lo_s = work["low"].where(~halt)
    cl_s = work["close"].where(~halt)
    h20 = float(hi_s.tail(20).max())
    l20 = float(lo_s.tail(20).min())
    h60 = float(hi_s.tail(60).max())
    l60 = float(lo_s.tail(60).min())
    paint = work.copy()
    paint["ma20"] = cl_s.rolling(20, min_periods=1).mean()
    span = max(float(hi_s.max()) - float(lo_s.min()), 1.0)
    arrow_h = span * 0.048
    arrow_gap = span * 0.034
    arrow_hw = 0.72
    # 抬高／壓低軸：箭頭不壓 K；上方只留一小截，不准大抬把 K 壓扁
    ymin, ymax = ax1.get_ylim()
    chip_head = span * 0.08
    ax1.set_ylim(
        min(ymin, float(lo_s.min()) - arrow_gap - arrow_h - span * 0.025),
        max(ymax, float(hi_s.max()) + arrow_gap + arrow_h + chip_head),
    )

    if ax_sig is not None:
        _tier = bool(getattr(ax1, "_wayne_tier", False))
        ax_sig.set_facecolor("#131C2E" if _tier else "#ffffff")
        ax_sig.set_yticks([])
        ax_sig.set_ylim(0, 1)
        # 與價格軸同 xlim（由呼叫端 set）；此處不硬塞舊 -0.8
        # 翻正：自畫直立兩行，不准 set_ylabel 預設側躺；靠軸左側、不切字
        ax_sig.set_ylabel("")
        if _tier:
            for yy, word, col in ((0.83, "量", "#C084FC"), (0.50, "警", "#FF5C6C"), (0.17, "低", "#38BDF8")):
                ax_sig.text(
                    -0.012, yy, word, transform=ax_sig.transAxes,
                    ha="right", va="center", fontproperties=_fp(8, "bold"),
                    color=col, clip_on=False, zorder=8,
                )
        else:
            ax_sig.text(
                -0.018, 0.5, "量能\n訊號",
                transform=ax_sig.transAxes, ha="right", va="center", rotation=0,
                fontproperties=_fp(8.5, "bold"), color="#37474f",
                clip_on=False, linespacing=1.15, zorder=8,
            )
        ax_sig.tick_params(axis="x", labelbottom=False, length=0)

    # 無成交：量能列留灰底佔槽，不准挖洞
    if ax_sig is not None:
        for i in range(n):
            if not bool(halt.iloc[i]):
                continue
            x = xs[i]
            ax_sig.add_patch(
                patches.Rectangle(
                    (x - 0.42, 0.05),
                    0.84,
                    0.9,
                    facecolor="#eceff1",
                    edgecolor="#ffffff",
                    lw=0.15,
                    zorder=2,
                )
            )

    sig = signal_work if signal_work is not None and not getattr(signal_work, "empty", True) else paint
    date_to_i = {str(paint["date"].iloc[i]): i for i in range(n)}
    # 買點日先算：同柱純藍▲／殘影與藍▲紅框互壓 → 只留買訊（不改 leave_zero 公式）
    buy_is_src_early, _sell_i_early = _nav_trade_marks(sig, card)
    buy_dates_paint = {
        str(sig["date"].iloc[i])
        for i in buy_is_src_early
        if 0 <= int(i) < len(sig)
    }
    # 同柱上箭尾：外資六角要排到這之下，不准疊在箭身上
    occupy: dict = {}
    for ev in collect_nav_mark_events(sig):
        i = date_to_i.get(str(ev.get("date") or ""))
        if i is None:
            continue
        x = xs[i]
        role = str(ev.get("role") or "")
        _tier = bool(getattr(ax1, "_wayne_tier", False))
        _age = (n - 1) - int(i)
        _fade_a = 0.22 if _tier and _age > 20 else (0.70 if _tier else 1.0)
        _fade_s = 0.65 if _tier and _age > 20 else 1.0
        if role in ("dn", "ghost_dn", "up", "ghost_up"):
            hi = float(paint["high"].iloc[i])
            lo = float(paint["low"].iloc[i])
            sc = float(ev.get("scale") or 1.0) * _fade_s
            hollow = bool(ev.get("hollow"))
            kind = str(ev.get("kind") or "")
            if role == "dn":
                tip = hi + arrow_gap
                pastel, ink = _NAV_TONE.get(kind, _NAV_GHOST)
                if kind[:1] == "h" and tip >= h20:
                    pastel = _lerp_hex(pastel, ink, 0.28)
                _nav_arrow(
                    ax1, tip, x, down=True, face=pastel, ink=ink,
                    arrow_h=arrow_h * sc, hw=arrow_hw * sc, hollow=hollow, z=6, alpha=_fade_a,
                )
            elif role == "ghost_dn":
                pastel, ink = _NAV_GHOST
                _nav_arrow(
                    ax1, hi + arrow_gap, x, down=True, face=pastel, ink=ink,
                    arrow_h=arrow_h * 0.78, hw=arrow_hw * 0.78, z=5, alpha=0.42,
                )
            elif role == "up":
                # 同柱已有買訊藍▲紅框 → 略過純藍▲，減少互壓（標仍在，規則未刪）
                if str(ev.get("date") or "") in buy_dates_paint:
                    continue
                tip = lo - arrow_gap
                pastel, ink = _NAV_TONE.get(kind, _NAV_GHOST)
                if kind[:1] == "l" and tip <= l20:
                    pastel = _lerp_hex(pastel, ink, 0.28)
                _nav_arrow(
                    ax1, tip, x, down=False, face=pastel, ink=ink,
                    arrow_h=arrow_h * sc, hw=arrow_hw * sc, hollow=hollow, z=6, alpha=_fade_a,
                )
                _note_mark_floor(occupy, i, float(tip) - arrow_h * sc)
            else:
                if str(ev.get("date") or "") in buy_dates_paint:
                    continue
                pastel, ink = _NAV_GHOST
                ghost_tip = lo - arrow_gap
                _nav_arrow(
                    ax1, ghost_tip, x, down=False, face=pastel, ink=ink,
                    arrow_h=arrow_h * 0.78, hw=arrow_hw * 0.78, z=5, alpha=0.42,
                )
                _note_mark_floor(occupy, i, float(ghost_tip) - arrow_h * 0.78)
            continue
        if ax_sig is None:
            continue
        # 上下兩排等高底＋同尺寸三角（上排中心 0.75、下排 0.25）
        if _tier:
            lane = 2 if role == "vol_a" else 1 if role == "warn" else 0
            col = "#C084FC" if role == "vol_a" else "#FF5C6C" if role == "warn" else "#38BDF8"
            band = 1.0 / 3.0
            y0 = lane * band + band * 0.11
            ax_sig.add_patch(patches.Rectangle(
                (x - 0.38, y0), 0.76, band * 0.78,
                facecolor=col, edgecolor="none", zorder=4,
            ))
        elif role == "warn":
            ax_sig.add_patch(
                patches.Rectangle(
                    (x - 0.45, 0.52), 0.9, 0.44,
                    facecolor=_NAV_SIG["warn_band"], edgecolor="none", alpha=0.62, zorder=1,
                )
            )
            _sig_arrow(ax_sig, x, 0.75, _NAV_SIG["warn"], _NAV_SIG["warn"], scale=1.15, z=5)
        elif role == "vol_a":
            _sig_arrow(ax_sig, x, 0.25, _NAV_SIG["vol_a"], _NAV_SIG["vol_a"], scale=1.15, z=6)
        elif role == "vol_low":
            ax_sig.add_patch(
                patches.Rectangle(
                    (x - 0.45, 0.04), 0.9, 0.44,
                    facecolor=_NAV_SIG["vol_low_band"], edgecolor="none", zorder=2,
                )
            )
            _sig_arrow(ax_sig, x, 0.25, _NAV_SIG["vol_low"], _NAV_SIG["vol_low"], scale=1.15, z=4)

    # 高低參考線；SMA20 可由呼叫端自畫（大量區月線／季線）
    if draw_ma20:
        ax1.plot(xs, paint["ma20"], color="#f9a825", linewidth=1.75, zorder=4, solid_capstyle="round")
    ax1.axhline(h60, color="#f48fb1", linewidth=1.25, zorder=2)
    ax1.axhline(l60, color="#81c784", linewidth=1.25, zorder=2)
    ax1.axhline(h20, color="#f8bbd0", linewidth=1.0, linestyle="--", zorder=2)
    ax1.axhline(l20, color="#80deea", linewidth=1.0, linestyle="--", zorder=2)

    # 買點／賣點也跟導航同一 180 日序列算，再對日期畫進近窗（短窗會假出藍▲）
    buy_src = sig
    buy_is_src, sell_i_src = _nav_trade_marks(buy_src, card)
    buy_dates = {str(buy_src["date"].iloc[i]) for i in buy_is_src if 0 <= int(i) < len(buy_src)}
    buy_is = [i for i in range(n) if str(paint["date"].iloc[i]) in buy_dates]
    # 時間軸內凡買點都畫藍▲紅框（不只最後一根）；導航／大量區同一路徑
    _paint_nav_buy_arrows(
        ax1, paint, buy_is, xs, arrow_h=arrow_h, arrow_gap=arrow_gap, span=span,
        occupy=occupy,
    )
    # 止穩觀察標（非買訊）：與藍▲紅框／純藍▲60低分開；規則見 stabilize_watch
    _paint_stabilize_marks(
        ax1,
        paint,
        None,
        xs,
        arrow_gap=arrow_gap,
        span=span,
        signal_work=buy_src,
        occupy=occupy,
    )
    # 外資升級／確認觀察標（測試版；非買訊）：琥珀六角；異於止穩◆／藍▲紅框
    # 呼叫端經 card["_foreign_sell_observe_idxs"] 注入（查股／大量區）
    _fs_idxs = None
    if isinstance(card, dict):
        _fs_idxs = card.get("_foreign_sell_observe_idxs")
    if _fs_idxs:
        _paint_foreign_sell_observe_marks(
            ax1, paint, _fs_idxs, xs, arrow_gap=arrow_gap, span=span, occupy=occupy,
        )
    if sell_i_src is not None:
        sell_d = str(buy_src["date"].iloc[int(sell_i_src)])
        if sell_d in date_to_i:
            i = date_to_i[sell_d]
            _nav_arrow(
                ax1,
                float(paint["high"].iloc[i]) + arrow_gap,
                xs[i],
                down=True,
                face=_NAV_TRADE_SELL,
                ink=_NAV_TRADE_SELL,
                arrow_h=arrow_h * 1.12,
                hw=0.88,
                z=8,
            )
    # LAB-ONLY：大量區疊層上的 W3／相對高點 glyph（旗標預設關＝no-op）
    _maybe_lab_lookup_marks(ax1, paint, xs, chart_kind="vol", card=card)
    if draw_legend:
        _draw_nav_legend(ax1, zone_mode=True)


def _paint_nav_on_axes(
    ax1, ax_sig, ax2, work: pd.DataFrame, stock_id: str, stock_name: str,
    *, compact: bool = False, card: Optional[dict] = None,
    db_path: str = "", phone_slate: bool = False,
) -> None:
    """同一套紫高／綠低箭頭。compact＝塞進介紹圖下半，圖例改一行標題，避免壓到 K。"""
    n = len(work)
    xs = np.arange(n, dtype=float)
    halt = work["is_halt"].fillna(False).astype(bool)
    hi_s = work["high"].where(~halt)
    lo_s = work["low"].where(~halt)
    cl_s = work["close"].where(~halt)
    h20 = float(hi_s.tail(20).max())
    l20 = float(lo_s.tail(20).min())
    h60 = float(hi_s.tail(60).max())
    l60 = float(lo_s.tail(60).min())
    work = work.copy()
    work["ma20"] = cl_s.rolling(20, min_periods=1).mean()
    work["vol_ma"] = work["volume"].where(~halt).rolling(20, min_periods=1).mean()
    tr = (work["high"] - work["low"]).where(~halt)
    work["atr20"] = tr.rolling(20, min_periods=5).mean()
    last = work.iloc[-1]
    span = max(float(hi_s.max()) - float(lo_s.min()), 1.0)
    arrow_h = span * 0.048
    # 箭頭尖端離影線留空，不准箭頭／圖例／Op 框壓到 K
    arrow_gap = span * 0.034
    arrow_hw = 0.72
    chip_head = span * 0.11  # 軸內上方留給 Op/Hi 框，K／箭頭不進這帶
    ymin = float(lo_s.min()) - arrow_gap - arrow_h - span * 0.03
    ymax = float(hi_s.max()) + arrow_gap + arrow_h + chip_head
    ax1.set_facecolor("#ffffff")
    ax_sig.set_facecolor("#131C2E" if phone_slate else "#ffffff")
    ax2.set_facecolor("#ffffff")
    ax1.axhspan(h20, ymax, color="#f8bbd0", alpha=0.16, zorder=0)
    ax1.axhspan(l20, h20, color="#fffde7", alpha=0.28, zorder=0)
    ax1.axhspan(ymin, l20, color="#c8e6c9", alpha=0.16, zorder=0)
    ax1.set_ylim(ymin, ymax)
    ax1.set_xlim(-0.8, n - 0.2)

    was_20h = was_20l = was_60l = was_near_h = was_near_l = False
    last_dn_i = last_up_i = -9
    occupy: dict = {}
    # 買點日先算：同柱純藍▲與藍▲紅框互壓時只留買訊（不改公式）
    _buy_is_pre, _ = _nav_trade_marks(work, card)
    buy_idx_paint = {int(i) for i in _buy_is_pre if 0 <= int(i) < n}
    opens = work["open"].to_numpy(dtype=float)
    closes = work["close"].to_numpy(dtype=float)
    highs = work["high"].to_numpy(dtype=float)
    lows = work["low"].to_numpy(dtype=float)
    halt_arr = halt.fillna(False).astype(bool).to_numpy()
    # 日 K＝查股共用 paint（結構／大量／導航同一套）
    candle_up = paint_lookup_ohlc_candles(
        ax1, xs, opens, highs, lows, closes, halt=halt_arr, span=span, z=3
    )
    candle_up = [bool(x) for x in candle_up]
    for i in np.flatnonzero(halt_arr):
        x = float(xs[i])
        ax_sig.add_patch(
            patches.Rectangle(
                (x - 0.42, 0.05), 0.84, 0.9,
                facecolor="#eceff1", edgecolor="#ffffff", lw=0.15, zorder=2,
            )
        )

    # 箭頭用 rolling 高低一次算完（pandas C 實作），不准每根重切片
    wick_h20_a = hi_s.rolling(20, min_periods=1).max().to_numpy(dtype=float)
    wick_l20_a = lo_s.rolling(20, min_periods=1).min().to_numpy(dtype=float)
    close_h20_a = cl_s.rolling(20, min_periods=1).max().to_numpy(dtype=float)
    close_l20_a = cl_s.rolling(20, min_periods=1).min().to_numpy(dtype=float)
    wick_l60_a = lo_s.rolling(60, min_periods=1).min().to_numpy(dtype=float)
    ma20_a = work["ma20"].to_numpy(dtype=float)
    vol_a_arr = pd.to_numeric(work["volume"], errors="coerce").fillna(0.0).to_numpy(dtype=float)
    vol_ma_a = pd.to_numeric(work["vol_ma"], errors="coerce").fillna(0.0).to_numpy(dtype=float)
    atr_a = pd.to_numeric(work["atr20"], errors="coerce").fillna(0.0).to_numpy(dtype=float)

    for i in range(n):
        op, cl = float(opens[i]), float(closes[i])
        hi, lo = float(highs[i]), float(lows[i])
        x = xs[i]
        is_halt = bool(halt_arr[i])
        if is_halt:
            continue

        wick_h20 = float(wick_h20_a[i]) if np.isfinite(wick_h20_a[i]) else hi
        wick_l20 = float(wick_l20_a[i]) if np.isfinite(wick_l20_a[i]) else lo
        close_h20 = float(close_h20_a[i]) if np.isfinite(close_h20_a[i]) else cl
        close_l20 = float(close_l20_a[i]) if np.isfinite(close_l20_a[i]) else cl
        wick_l60 = float(wick_l60_a[i]) if np.isfinite(wick_l60_a[i]) else lo
        ma20_i = float(ma20_a[i] or 0)
        bias_i = ((cl - ma20_i) / ma20_i * 100.0) if ma20_i else 0.0
        hh, ll = close_h20, close_l20
        rsv = ((cl - ll) / (hh - ll) * 100.0) if hh > ll else 50.0
        is_20h = hi >= wick_h20 * 0.999 or cl >= close_h20 * 0.998
        is_20l = lo <= wick_l20 * 1.001 or cl <= close_l20 * 1.002
        is_60l = lo <= wick_l60 * 1.001
        leave_h = was_20h and not is_20h
        leave_l = was_20l and not is_20l
        vol_a = float(vol_a_arr[i] or 0) >= float(vol_ma_a[i] or 1) * 2.0
        atr = float(atr_a[i] or 0)
        vol_low = bool(cl > 0 and atr / cl < 0.018)
        warn = rsv >= 80 or bias_i >= 8.0 or cl >= close_h20 * 0.99
        near_h = not is_20h and hi >= wick_h20 * 0.985
        near_l = not is_20l and lo <= wick_l20 * 1.015
        dn_pick = None
        if is_20h and not was_20h:
            dn_pick = ("h20", 1.0, False)
        elif leave_h:
            dn_pick = ("h20_leave", 1.06, False)
        elif near_h and not was_near_h:
            dn_pick = ("h20_near", 0.72, True)
        up_pick = None
        if is_60l and not was_60l:
            up_pick = ("l60", 1.06, False)
        elif is_20l and not was_20l:
            up_pick = ("l20", 1.0, False)
        elif leave_l:
            up_pick = ("l20_leave", 1.06, False)
        elif near_l and not was_near_l:
            up_pick = ("l20_near", 0.72, True)
        if dn_pick and dn_pick[0] in ("h20_near", "h20_leave") and i - last_dn_i < 2:
            dn_pick = None
        if up_pick and up_pick[0] in ("l20_near", "l20_leave") and i - last_up_i < 2:
            up_pick = None
        if dn_pick:
            kind, sc, hollow = dn_pick
            tip = hi + arrow_gap
            pastel, ink = _NAV_TONE[kind]
            if kind[0] == "h" and tip >= h20:
                pastel = _lerp_hex(pastel, ink, 0.28)
            _age = (n - 1) - int(i)
            _a, sc = (1.0, sc)
            if phone_slate:
                _a, sc = (0.22, sc * 0.65) if _age > 20 else (0.70, sc)
            # 接近＝空心；脫離＝實心異色（不半透明，免得跟殘影糊）；殘影另畫灰藍
            _nav_arrow(
                ax1,
                tip,
                x,
                down=True,
                face=pastel,
                ink=ink,
                arrow_h=arrow_h * sc,
                hw=arrow_hw * sc,
                z=6,
                hollow=hollow,
                alpha=_a,
            )
            last_dn_i = i
        elif is_20h and was_20h and i - last_dn_i <= 6:
            # 仍貼 20 高：灰藍殘影，不當新觸發
            tip = hi + arrow_gap
            pastel, ink = _NAV_GHOST
            _gsc = 0.78 * (0.65 if phone_slate and (n - 1) - int(i) > 20 else 1.0)
            _ga = 0.22 if phone_slate else 0.42
            _nav_arrow(
                ax1,
                tip,
                x,
                down=True,
                face=pastel,
                ink=ink,
                arrow_h=arrow_h * _gsc,
                hw=arrow_hw * _gsc,
                z=5,
                alpha=_ga,
            )
        if up_pick:
            kind, sc, hollow = up_pick
            last_up_i = i
            # 同柱已有買訊藍▲紅框 → 略過純藍▲，減少互壓
            if int(i) not in buy_idx_paint:
                tip = lo - arrow_gap
                pastel, ink = _NAV_TONE[kind]
                if kind[0] == "l" and tip <= l20:
                    pastel = _lerp_hex(pastel, ink, 0.28)
                _age = (n - 1) - int(i)
                _a, sc = (1.0, sc)
                if phone_slate:
                    _a, sc = (0.22, sc * 0.65) if _age > 20 else (0.70, sc)
                _nav_arrow(
                    ax1,
                    tip,
                    x,
                    down=False,
                    face=pastel,
                    ink=ink,
                    arrow_h=arrow_h * sc,
                    hw=arrow_hw * sc,
                    z=6,
                    hollow=hollow,
                    alpha=_a,
                )
                _note_mark_floor(occupy, int(i), float(tip) - arrow_h * sc)
        elif (is_20l or is_60l) and (was_20l or was_60l) and i - last_up_i <= 6:
            if int(i) not in buy_idx_paint:
                tip = lo - arrow_gap
                pastel, ink = _NAV_GHOST
                _nav_arrow(
                    ax1,
                    tip,
                    x,
                    down=False,
                    face=pastel,
                    ink=ink,
                    arrow_h=arrow_h * 0.78,
                    hw=arrow_hw * 0.78,
                    z=5,
                    alpha=0.42,
                )
                _note_mark_floor(occupy, int(i), float(tip) - arrow_h * 0.78)
        if phone_slate:
            def _lane(xv, lane, color):
                band = 1.0 / 3.0
                y0 = lane * band + band * 0.11
                ax_sig.add_patch(patches.Rectangle(
                    (xv - 0.38, y0), 0.76, band * 0.78,
                    facecolor=color, edgecolor="none", zorder=4,
                ))
            if vol_a:
                _lane(x, 2, "#C084FC")
            if warn:
                _lane(x, 1, "#FF5C6C")
            if vol_low:
                _lane(x, 0, "#38BDF8")
        else:
            if warn:
                ax_sig.add_patch(patches.Rectangle(
                    (x - 0.45, 0.52), 0.9, 0.44,
                    facecolor=_NAV_SIG["warn_band"], edgecolor="none", alpha=0.62, zorder=1,
                ))
                _sig_arrow(ax_sig, x, 0.75, _NAV_SIG["warn"], _NAV_SIG["warn"], scale=1.15, z=5)
            if vol_low:
                ax_sig.add_patch(patches.Rectangle(
                    (x - 0.45, 0.04), 0.9, 0.44,
                    facecolor=_NAV_SIG["vol_low_band"], edgecolor="none", zorder=2,
                ))
            if vol_a:
                _sig_arrow(ax_sig, x, 0.25, _NAV_SIG["vol_a"], _NAV_SIG["vol_a"], scale=1.15, z=6)
            elif vol_low:
                _sig_arrow(ax_sig, x, 0.25, _NAV_SIG["vol_low"], _NAV_SIG["vol_low"], scale=1.15, z=4)
        was_20h, was_20l, was_60l = is_20h, is_20l, is_60l
        was_near_h, was_near_l = near_h, near_l

    buy_is, sell_i = _nav_trade_marks(work, card)
    trade_note = ""
    if _paint_nav_buy_arrows(
        ax1, work, buy_is, xs, arrow_h=arrow_h, arrow_gap=arrow_gap, span=span,
        occupy=occupy,
    ):
        trade_note = "　買↑藍▲紅框"
    if _paint_stabilize_marks(
        ax1, work, None, xs, arrow_gap=arrow_gap, span=span, occupy=occupy,
    ):
        trade_note += "　止穩◆觀察"
    # 外資升級／確認觀察標（測試版；非買訊）：琥珀六角；圖說見圖例
    try:
        fs_idxs = None
        if isinstance(card, dict):
            fs_idxs = card.get("_foreign_sell_observe_idxs")
        if fs_idxs is None and db_path and stock_id:
            from foreign_sell_display import (
                stock_observe_bar_index,
                stock_observe_hit,
            )

            hit = stock_observe_hit(str(db_path), str(stock_id))
            if hit is not None:
                dates = [str(work["date"].iloc[i]) for i in range(len(work))]
                fs_idxs = stock_observe_bar_index(dates, hit)
        if fs_idxs and _paint_foreign_sell_observe_marks(
            ax1, work, fs_idxs, xs, arrow_gap=arrow_gap, span=span, occupy=occupy,
        ):
            trade_note += "　橘六角觀察"
    except Exception:
        pass
    if sell_i is not None:
        i = int(sell_i)
        hi = float(work["high"].iloc[i])
        _nav_arrow(
            ax1, hi + arrow_gap, xs[i], down=True,
            face=_NAV_TRADE_SELL, ink=_NAV_TRADE_SELL,
            arrow_h=arrow_h * 1.12, hw=0.88, z=8,
        )
        trade_note += "　賣↓橙"
    # LAB-ONLY：W3 起漲／相對高點賣 glyph（旗標預設關＝no-op）
    _maybe_lab_lookup_marks(ax1, work, xs, chart_kind="nav", card=card)

    ax1.plot(xs, work["ma20"], color="#f9a825", linewidth=1.2 if phone_slate else 1.85, zorder=4)
    # 壓撐參考線宜細
    ax1.axhline(h60, color="#f48fb1", linewidth=0.95)
    ax1.axhline(l60, color="#81c784", linewidth=0.95)
    ax1.axhline(h20, color="#f8bbd0", linewidth=0.80, linestyle="--")
    ax1.axhline(l20, color="#80deea", linewidth=0.80, linestyle="--")
    live_note = ""
    if "is_live" in work.columns and bool(pd.Series(work["is_live"]).fillna(False).iloc[-1]):
        t = str(work["_live_time"].iloc[-1] or "") if "_live_time" in work.columns else ""
        try:
            from live_quote import mis_session_label

            live_note = f"  ·{mis_session_label(t)}" + (f" {t[:5]}" if t else "")
        except Exception:
            live_note = "  ·盤中即時"
    # 時間戳改由 draw_from_ohlc 整圖右上畫；標題不再塞日時
    title = (
        f"180日高低導航{live_note}　實心觸發／空心接近／灰藍殘影／高紫橙／低綠青藍{trade_note}"
        if compact
        else (
            f"{stock_id} {stock_name} (日K線) 180日區間 (季) 絕對高低點導航\n"
            f"{live_note.strip()}{trade_note}　WayneBot ® 2026".strip()
        )
    )
    if phone_slate and not compact:
        title = ""
    ax1.set_title(title, fontproperties=_fp(10 if compact else 13, "bold"), pad=2 if phone_slate else (8 if compact else 68))
    ax1.grid(True, linestyle=(0, (1.2, 1.6)), linewidth=0.5, color="#bdbdbd", zorder=1)
    if not compact and not phone_slate:
        _draw_nav_legend(ax1)
    if phone_slate:
        ax1.yaxis.tick_left()
        ax1.yaxis.set_label_position("left")
    else:
        ax1.yaxis.tick_right()
        ax1.yaxis.set_label_position("right")
    ax1.tick_params(
        labelsize=8 if compact else 9,
        labelbottom=False,
        bottom=False,
        left=bool(phone_slate),
        right=not phone_slate,
        labelleft=bool(phone_slate),
        labelright=not phone_slate,
    )
    for lab in ax1.get_yticklabels():
        lab.set_fontproperties(_fp(8 if compact else 9))
    if not compact and not phone_slate:
        # 放在軸內最上空白帶（chip_head），有底框但不壓 K／箭頭
        ax1.text(
            0.004, 0.992,
            f"Op:{_fmt_price(last['open'])}  Hi:{_fmt_price(last['high'])}  "
            f"Lo:{_fmt_price(last['low'])}  Cl:{_fmt_price(last['close'])}"
            f"    SMA(20): {_fmt_price(last['ma20'])}",
            transform=ax1.transAxes, ha="left", va="top",
            fontproperties=_fp(10, "bold"), color="#1b5e20", zorder=9,
            bbox=dict(boxstyle="round,pad=0.25", facecolor="#e8f5e9", edgecolor="#a5d6a7", linewidth=0.6),
            clip_on=False,
        )
    ax_sig.set_yticks([])
    ax_sig.set_ylim(0, 1)
    ax_sig.set_xlim(-0.8, n - 0.2)
    if compact:
        ax_sig.set_ylabel("")
    else:
        ax_sig.set_ylabel("")
        if phone_slate:
            for yy, word, col in ((0.83, "量", "#C084FC"), (0.50, "警", "#FF5C6C"), (0.17, "低", "#38BDF8")):
                ax_sig.text(
                    -0.012, yy, word, transform=ax_sig.transAxes,
                    ha="right", va="center", fontproperties=_fp(8, "bold"),
                    color=col, clip_on=False, zorder=8,
                )
        else:
            ax_sig.text(
                -0.045, 0.5, "量能\n訊號",
                transform=ax_sig.transAxes, ha="right", va="center",
                fontproperties=_fp(8.5, "bold"), color="#37474f",
                clip_on=False, linespacing=1.15, zorder=8,
            )
    ax_sig.tick_params(axis="x", labelbottom=False, length=0)
    vol_heights, vol_ylim, vol_missing = paint_lookup_volume_bars(
        ax2, xs, work["volume"], candle_up, halt=halt_arr, z=3
    )
    ax2.set_ylim(0, vol_ylim * 1.14)  # 上方留空給「量 xxx張」，不准壓量柱頂
    if phone_slate:
        ax2.yaxis.tick_left()
        ax2.yaxis.set_label_position("left")
    else:
        ax2.yaxis.tick_right()
        ax2.yaxis.set_label_position("right")
    ax2.tick_params(labelsize=8 if compact else 9)
    ax2.set_xlim(-0.8, n - 0.2)
    ax2.text(
        0.006, 0.96, format_nav_volume_label(last["volume"]),
        transform=ax2.transAxes, fontproperties=_fp(9 if compact else 10, "bold"),
        va="top", zorder=4,
        bbox=dict(
            boxstyle="round,pad=0.2",
            facecolor="#1E293B" if phone_slate else "#eceff1",
            edgecolor="none",
        ),
        color="#F8FAFC" if phone_slate else "#263238",
        clip_on=False,
    )
    ax2.grid(True, linestyle=(0, (1.2, 1.6)), linewidth=0.5, color="#bdbdbd")
    months, mpos = [], []
    prev_m = None
    for i, dt in enumerate(work["dt"]):
        key = (dt.year, dt.month)
        if key != prev_m:
            months.append(f"{int(dt.month)}月'{int(dt.year) % 100:02d}")
            mpos.append(i)
            prev_m = key
    _set_staggered_month_ticks(
        ax2, months, mpos, compact=compact,
        allow_stagger=not phone_slate,
        tick_color="#CBD5E1" if phone_slate else "#37474f",
    )
    for lab in ax2.get_yticklabels():
        lab.set_fontproperties(_fp(8 if compact else 9))


@_mpl_serial
def draw_from_ohlc(
    df: pd.DataFrame,
    stock_id: str,
    stock_name: str,
    save_path: str,
    *,
    already_normalized: bool = False,
    db_path: str = "",
) -> str:
    """橫式高低導航：價格列放 20 高／低／脫離／60低；量能列放量能異常、警告、月波動低。"""
    work = _nav_work_or_none(df, already_normalized)
    if work is None:
        return ""
    # 畫圖才對開市日軸：缺列＝前收停價＋量0；週末／國定假不進軸（短快取）
    # 與大量區／結構同 skip：官方確認無列／全市場空日不准發明假柱
    skip_invent: Optional[set] = None
    path = str(db_path or "").strip()
    sid0 = str(stock_id or "").strip()
    if path and sid0 and not work.empty:
        try:
            from vol_zone_chart import (
                load_confirmed_absent_dates,
                market_wide_empty_open_days,
            )

            d0 = str(work["date"].iloc[0]).replace("-", "")[:8]
            d1 = str(work["date"].iloc[-1]).replace("-", "")[:8]
            skip_invent = set(load_confirmed_absent_dates(sid0, path, d0, d1) or [])
            skip_invent |= set(market_wide_empty_open_days(path, d0, d1) or [])
        except Exception:
            skip_invent = None
    work = align_ohlc_cached(
        work, sid0, skip_invent_dates=skip_invent if skip_invent else None
    )
    if work is None or work.empty:
        return ""
    work["dt"] = pd.to_datetime(work["date"].astype(str), format="%Y%m%d", errors="coerce")
    work = work.dropna(subset=["dt"]).reset_index(drop=True)
    if work.empty:
        return ""
    if "is_halt" not in work.columns:
        work["is_halt"] = False
    # 同檔同 as_of 短 memo（點導航鈕連按）
    last_d = str(work["date"].iloc[-1])[:8]
    last_c = 0.0
    try:
        last_c = float(work["close"].iloc[-1])
    except Exception:
        last_c = 0.0
    memo_key = (
        "nav180",
        str(stock_id or ""),
        last_d,
        round(last_c, 4),
        int(len(work)),
        int(NAV_CHART_DPI),
        bool(already_normalized),
        "vol-min-v1-fs-observe-v1-night-nav180q",
    )
    hit = _lookup_render_memo_get(memo_key, save_path)
    if hit:
        return hit
    os.makedirs(os.path.dirname(save_path) or ".", exist_ok=True)
    fig = plt.figure(figsize=(1600 / 140.0, 900 / 140.0), dpi=140, facecolor="#0b0f17")
    # 表頭 10%＋快報 4% 在軸外；圖例 8、主圖 51、訊號 4、量 15、註腳 8。
    gs = fig.add_gridspec(
        4, 3,
        height_ratios=(8, 56, 8, 16),
        width_ratios=(75, 2, 23),
        hspace=0.06,
        wspace=0.02,
        left=0.07, right=0.985, top=0.84, bottom=0.145,
    )
    ax_leg = fig.add_subplot(gs[0, :])
    ax1 = fig.add_subplot(gs[1, 0])
    ax_sig = fig.add_subplot(gs[2, 0], sharex=ax1)
    ax2 = fig.add_subplot(gs[3, 0], sharex=ax1)
    ax_side = fig.add_subplot(gs[1, 2])
    ax_leg.set_axis_off()
    ax_leg.set_facecolor("#0F172A")
    ax_side.set_axis_off()
    ax_side.set_facecolor("#1E293B")
    from matplotlib.patches import FancyBboxPatch as _SideBox
    ax_side.add_patch(_SideBox(
        (0.0, 0.0), 1.0, 1.0,
        boxstyle="round,pad=0.008,rounding_size=0.02",
        facecolor="#1E293B", edgecolor="#334155", linewidth=1.0,
        transform=ax_side.transAxes, zorder=1, clip_on=False,
    ))
    _paint_nav_on_axes(
        ax1,
        ax_sig,
        ax2,
        work,
        stock_id,
        stock_name,
        compact=False,
        db_path=str(db_path or ""),
        phone_slate=True,
    )
    try:
        _draw_nav_legend(ax_leg, dock=True)
    except Exception:
        logger.exception("180日圖例略過 sid=%s", stock_id)
    try:
        from lookup_capsule import (
            dist_pct,
            extend_right_margin,
            paint_anchor,
            paint_circle,
            place_right_leaders,
        )

        extend_right_margin(ax1, 0.12)
        hi_i = int(work["high"].astype(float).idxmax())
        lo_i = int(work["low"].astype(float).idxmin())
        hi_v = float(work["high"].iloc[hi_i])
        lo_v = float(work["low"].iloc[lo_i])
        cl = float(work["close"].iloc[-1])
        span_px = max(hi_v - lo_v, 1.0)
        pct_hi = dist_pct(hi_v, cl)
        pct_lo = dist_pct(lo_v, cl)
        pos = (cl - lo_v) / span_px * 100.0
        buy_is, _sell = _nav_trade_marks(work)
        bi = int(buy_is[-1]) if buy_is else None
        buy_px = float(work["close"].iloc[bi]) if bi is not None else 0.0
        bd = str(work["date"].iloc[bi]) if bi is not None else ""
        hd = str(work["date"].iloc[hi_i])
        ld = str(work["date"].iloc[lo_i])
        last_i = float(len(work) - 1)
        place_right_leaders(ax1, [
            {"n": 1, "color": "#FF7A85", "x": float(hi_i), "y": hi_v},
            {"n": 4, "color": "#FDE047", "x": last_i, "y": cl},
        ])
        y0, y1 = ax1.get_ylim()
        yspan = max(y1 - y0, 1.0)
        if bi is not None:
            x3 = max(float(ax1.get_xlim()[0]) + 1.0, float(bi) - 14.0)
            y3 = min(y1 - yspan * 0.05, float(work["high"].iloc[bi]) + yspan * 0.12)
            ax1.plot(
                [x3, float(bi)], [y3, float(work["low"].iloc[bi])],
                color="#38BDF8", lw=0.9, zorder=7, solid_capstyle="round",
            )
            paint_anchor(ax1, float(bi), float(work["low"].iloc[bi]), "#38BDF8")
            paint_circle(ax1, x3, y3, 3, "#38BDF8")
        x2 = min(float(ax1.get_xlim()[1]) * 0.0 + float(lo_i) + 16.0, float(ax1.get_xlim()[1]) - 8.0)
        y2 = max(y0 + yspan * 0.05, lo_v - yspan * 0.08)
        ax1.plot(
            [x2, float(lo_i)], [y2, lo_v],
            color="#4ADE80", lw=0.9, zorder=7, solid_capstyle="round",
        )
        paint_anchor(ax1, float(lo_i), lo_v, "#4ADE80")
        paint_circle(ax1, x2, y2, 2, "#4ADE80")
        ax_side.set_xlim(0, 1)
        ax_side.set_ylim(0, 1)
        side_rows = [
            (1, "#FF7A85", f"半年最高 {hi_v:.2f}", f"{hd[:4]}/{hd[4:6]}/{hd[6:8]}  {pct_hi:+.1f}%"),
            (2, "#4ADE80", f"半年最低 {lo_v:.2f}", f"{ld[:4]}/{ld[4:6]}/{ld[6:8]}  {pct_lo:+.1f}%"),
            (3, "#38BDF8", "最近確認買訊", "窗內沒有" if bi is None else f"{bd[:4]}/{bd[4:6]}/{bd[6:8]} @{buy_px:.2f}"),
            (4, "#FDE047", f"目前位階 {cl:.2f}", f"180日區間 {pos:.0f}%"),
        ]
        ax_side.text(
            0.08, 0.985, "180日導航戰情", transform=ax_side.transAxes,
            ha="left", va="top", fontproperties=_fp(12, "bold"), color="#F8FAFC", zorder=5,
        )
        side_y = (0.78, 0.60, 0.40, 0.18)
        for i, (n, col, a, b) in enumerate(side_rows):
            yy = side_y[i]
            paint_circle(ax_side, 0.10, yy, n, col, s=280)
            ax_side.text(
                0.20, yy + 0.035, a, transform=ax_side.transAxes,
                ha="left", va="center", fontproperties=_fp(10, "bold"), color="#F8FAFC", zorder=5,
            )
            ax_side.text(
                0.20, yy - 0.035, b, transform=ax_side.transAxes,
                ha="left", va="center", fontproperties=_fp(9), color="#CBD5E1", zorder=5,
            )
            if n == 3 and bi is not None and buy_px > 0:
                after = pd.to_numeric(work["high"].iloc[int(bi) + 1 :], errors="coerce")
                hi_after = float(after.max()) if len(after) and pd.notna(after.max()) else float(buy_px)
                mfe = (hi_after / float(buy_px) - 1.0) * 100.0
                held = (float(cl) / float(buy_px) - 1.0) * 100.0
                ax_side.text(
                    0.20, yy - 0.10,
                    f"買訊後最高 {mfe:+.1f}%｜至今 {held:+.1f}%",
                    transform=ax_side.transAxes, ha="left", va="center",
                    fontproperties=_fp(8, "bold"), color="#FDE047", zorder=5,
                )
        bar_y = 0.08
        from matplotlib.patches import FancyBboxPatch
        ax_side.add_patch(FancyBboxPatch(
            (0.08, bar_y), 0.84, 0.028,
            boxstyle="square,pad=0", facecolor="#334155", edgecolor="none",
            transform=ax_side.transAxes, zorder=3,
        ))
        ax_side.add_patch(FancyBboxPatch(
            (0.08, bar_y), max(0.04, 0.84 * pos / 100.0), 0.028,
            boxstyle="square,pad=0", facecolor="#FBBF24", edgecolor="none",
            transform=ax_side.transAxes, zorder=4,
        ))
        for t in list(ax2.texts):
            if "張" in str(t.get_text() or ""):
                t.set_visible(False)
        configure_lookup_vol_axis(
            ax2, float(pd.to_numeric(work["volume"], errors="coerce").max() or 0)
        )
        last_vol = float(pd.to_numeric(work["volume"], errors="coerce").iloc[-1] or 0)
        ax2.text(
            0.98, 0.98, f"量 {int(round(last_vol)):,}張",
            transform=ax2.transAxes, ha="right", va="top",
            fontproperties=_fp(8, "bold"), color="#CBD5E1", zorder=6, clip_on=False,
        )
    except Exception:
        logger.exception("180日導航戰情卡略過 sid=%s", stock_id)
    for _ax in (ax1, ax_sig, ax2):
        _ax.set_facecolor("#0F172A")
        _ax.yaxis.tick_left()
        _ax.tick_params(colors="#CBD5E1", labelleft=True, labelright=False)
        for _sp in _ax.spines.values():
            _sp.set_color("#64748B")
    # 上緣留給共用表頭；下緣留給錯開月標＋腳註，月標不准壓腳註
    fig.subplots_adjust(left=0.07, right=0.985, top=0.805, bottom=0.155)
    try:
        from industry_fine import extra_tags_for
        from lookup_capsule import paint_capsule_header

        theme = ""
        tags = extra_tags_for(str(stock_id or ""))
        if tags:
            theme = str(tags[0])
        prev_c = float(work["close"].iloc[-2]) if len(work) >= 2 else last_c
        delta = last_c - prev_c
        pct = (delta / prev_c * 100.0) if prev_c else 0.0
        line2 = "180日導航"
        fine = ""
        if path:
            import sqlite3 as _sql
            _c = _sql.connect(path, timeout=4)
            try:
                row = _c.execute(
                    "SELECT market_type, industry FROM stock_universe WHERE stock_id=?",
                    (str(stock_id),),
                ).fetchone()
            finally:
                _c.close()
            if row:
                from wayne_db import listing_zh
                bits = [listing_zh(row[0]) or "", str(row[1] or "").strip()]
                line2 = "｜".join(b for b in bits if b)
                if line2:
                    line2 = line2 + "｜180日導航"
        try:
            from industry_fine import load_cached_fine_industry
            mine = load_cached_fine_industry(path, [str(stock_id)], max_age_days=3650).get(str(stock_id)) or {}
            fine = str(mine.get("finest") or "").strip()
        except Exception:
            fine = ""
        if fine and fine not in line2:
            line2 = line2.replace("｜180日導航", f"｜{fine}｜180日導航")
        ohlc = (
            float(work["open"].iloc[-1]),
            float(work["high"].iloc[-1]),
            float(work["low"].iloc[-1]),
            float(work["close"].iloc[-1]),
        )
        from decision_card_signals import format_card_query_stamp

        nav_live = "is_live" in work.columns and bool(pd.Series(work["is_live"]).fillna(False).iloc[-1])
        nav_qs = ""
        if "quote_source" in work.columns:
            try:
                nav_qs = str(work["quote_source"].dropna().iloc[-1] or "")
            except Exception:
                nav_qs = ""
        date_s, clock_s = format_card_query_stamp(
            is_live=nav_live,
            latest_date=last_d,
            quote_source=nav_qs,
            stock_id=str(stock_id or ""),
        )
        paint_capsule_header(
            fig, sid=str(stock_id), name=str(stock_name), theme=theme,
            line2=line2, price=last_c, change=delta, pct=pct,
            stamp=f"{date_s} {clock_s}".strip(),
            ohlc=ohlc,
        )
        sma20 = float(pd.to_numeric(work["close"], errors="coerce").tail(20).mean())
        last_vol = float(pd.to_numeric(work["volume"], errors="coerce").iloc[-1] or 0)
        from lookup_capsule import paint_ohlc_strip

        px_word = "現" if nav_live else "收"
        paint_ohlc_strip(
            fig,
            f"開 {ohlc[0]:.0f}｜高 {ohlc[1]:.0f}｜低 {ohlc[2]:.0f}｜{px_word} {ohlc[3]:.0f}"
            f"｜量 {int(round(last_vol)):,}張｜SMA(20) {sma20:.0f}",
        )
    except Exception:
        logger.exception("180日導航表頭略過 sid=%s", stock_id)
    # 查詢時間：整圖右上（台北）；不塞進標題、不壓 K
    try:
        from decision_card_signals import format_card_query_stamp

        is_live = "is_live" in work.columns and bool(pd.Series(work["is_live"]).fillna(False).iloc[-1])
        qs = ""
        if "quote_source" in work.columns:
            try:
                qs = str(work["quote_source"].dropna().iloc[-1] or "")
            except Exception:
                qs = ""
        date_s, clock_s = format_card_query_stamp(
            is_live=is_live,
            latest_date=last_d,
            quote_source=qs,
            stock_id=str(stock_id or ""),
        )
        _ = (date_s, clock_s)
    except Exception:
        pass
    halt_n = int(work["is_halt"].fillna(False).astype(bool).sum()) if "is_halt" in work.columns else 0
    fill_n = 0
    if "no_trade_fill" in work.columns:
        fill_n = int(work["no_trade_fill"].fillna(False).astype(bool).sum())
    else:
        fill_n = int(getattr(work, "attrs", {}).get("no_trade_fill_n") or 0)
    no_trade_note = ""
    if halt_n > 0:
        no_trade_note = (
            f"　無成交／停價 {halt_n} 日＝灰短K＋量柱貼底（不准挖洞）"
            + (f"（其中開市缺列補前收 {fill_n}）" if fill_n else "")
            + "，非假行情"
        )
    foot_lines = [
        "實心＝當日觸發　空心＝接近　淡底＝20日以前歷史訊號。K 陽紅陰綠＝收相對開。",
        "20低／60低＝紅箭頭代理；過 ma60_lower 確認才當買訊，未確認仍不當買。止穩◆＝觀察非買。",
        "量能列：紫＝量能異常　紅＝警告　藍＝月波動低。開市日軸連續，週末假日不進軸。",
    ]
    if no_trade_note:
        foot_lines.append(no_trade_note.strip())
    fig.text(
        0.04, 0.008, "\n".join(foot_lines),
        ha="left", va="bottom", fontproperties=_fp(8, "bold"), color="#CBD5E1",
        linespacing=1.45,
    )
    _dark_ink = {
        "#000000", "#111111", "#212121", "#263238", "#333333",
        "#37474f", "#455a64", "#546e7a", "k", "black",
    }
    for _ax in (ax1, ax_sig, ax2):
        for _t in _ax.texts:
            if str(_t.get_color()).lower() in _dark_ink:
                _t.set_color("#E2E8F0")
    try:
        from ink_chart_theme import apply_night_glass

        apply_night_glass(fig)
    except Exception:
        logger.debug("180日導航夜空套皮略過", exc_info=True)
    _savefig_lookup_png(fig, save_path, 140)
    plt.close()
    _lookup_render_memo_put(memo_key, save_path)
    return save_path


def generate_chart(
    stock_id: str,
    stock_name: str = "",
    db_path: str = None,
    save_path: str = None,
    df=None,
    *,
    already_normalized: bool = False,
) -> str:
    sid = str(stock_id).strip()
    if df is None or getattr(df, "empty", True):
        df = _load_ohlc(sid, db_path, 180)
        # 話筒 180 日圖用官方未還原日K，與大量區／結構圖同一套高低。
        # 除息還原仍留在獲利計算，不改 leave_zero。
        already_normalized = True
        if df is not None and not getattr(df, "empty", True) and "is_halt" not in df.columns:
            df = df.copy()
            df["is_halt"] = False
    else:
        df = df.tail(180).copy()
    if df.empty:
        return ""
    name = stock_name or str(df["stock_name"].iloc[-1] or sid)
    out = save_path or os.path.join(get_charts_dir(), f"{sid}.png")
    return draw_from_ohlc(
        df,
        sid,
        name,
        out,
        already_normalized=already_normalized,
        db_path=str(db_path or ""),
    )


@_mpl_serial
def render_decision_summary_png(card: dict, save_path: str) -> str:
    """窄圖 + 超大字：Telegram 會把圖縮成對話框寬，只有窄圖大 pt 才看得清。"""
    from matplotlib.patches import FancyBboxPatch

    code = str(card.get("stock_id") or "")
    name = str(card.get("stock_name") or "")
    close = card.get("close")
    chg = card.get("change_pct")
    profit = _latest_profit(card)
    dist = card.get("dist_h20")
    os.makedirs(os.path.dirname(save_path) or ".", exist_ok=True)

    fig, ax = plt.subplots(figsize=(4.4, 3.7), dpi=200)
    fig.patch.set_facecolor("#F4F6FB")
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")
    ax.add_patch(
        FancyBboxPatch(
            (0.03, 0.05),
            0.94,
            0.90,
            boxstyle="round,pad=0.02,rounding_size=0.04",
            facecolor="#FFFFFF",
            edgecolor="#D0D7E2",
            linewidth=1.4,
            transform=ax.transAxes,
        )
    )
    ax.text(0.08, 0.86, f"{code}  {name}", transform=ax.transAxes, fontproperties=_fp(20, "bold"),
            color="#111827", ha="left", va="center")
    close_s = _fmt_num(close, 2)
    chip = quote_limit_chip_colors(
        quote_limit_side(close, card.get("prev_close"), chg, emerging=_card_is_emerging(card))
    )
    if chip:
        bg, fg = chip
        fw, fh = float(fig.get_figwidth() or 4.4), float(fig.get_figheight() or 3.7)
        w = _glyph_w_pt(close_s, 48, 800) / 72.0 / fw + 0.04
        h = 48 / 72.0 / fh + 0.04
        ax.add_patch(
            patches.Rectangle(
                (0.06, 0.58 - h / 2), w, h,
                facecolor=bg, edgecolor=bg, linewidth=0,
                transform=ax.transAxes, zorder=2,
            )
        )
        ax.text(0.08, 0.58, close_s, transform=ax.transAxes, fontproperties=_fp(48, "bold"),
                color=fg, ha="left", va="center", zorder=3)
        ax.text(0.08, 0.34, _fmt_pct(chg), transform=ax.transAxes, fontproperties=_fp(28, "bold"),
                color=_chg_color(chg), ha="left", va="center")
    else:
        ax.text(0.08, 0.58, close_s, transform=ax.transAxes, fontproperties=_fp(48, "bold"),
                color="#111827", ha="left", va="center")
        ax.text(0.08, 0.34, _fmt_pct(chg), transform=ax.transAxes, fontproperties=_fp(28, "bold"),
                color=_chg_color(chg), ha="left", va="center")
    ax.text(0.08, 0.16, f"獲利 {_fmt_pct(profit)}", transform=ax.transAxes, fontproperties=_fp(18, "bold"),
            color=_chg_color(profit), ha="left", va="center")
    ax.text(0.08, 0.07, f"距20日高 {_fmt_pct(dist)}", transform=ax.transAxes, fontproperties=_fp(18, "bold"),
            color=_chg_color(dist), ha="left", va="center")
    fig.savefig(save_path, dpi=200, bbox_inches="tight", pad_inches=0.08, facecolor=fig.get_facecolor())
    plt.close(fig)
    return save_path


@_mpl_serial
def render_decision_table_png(card: dict, save_path: str, part: int = 1) -> str:
    """窄圖大字 20 日表。拆成兩張（各 4～5 欄），手機上才不會被壓成螞蟻字。"""
    from matplotlib.patches import FancyBboxPatch

    code = str(card.get("stock_id") or "")
    name = str(card.get("stock_name") or "")
    rows = _table_records(card)
    os.makedirs(os.path.dirname(save_path) or ".", exist_ok=True)
    n_rows = max(len(rows), 1)
    fig_h = 2.2 + n_rows * 0.42
    fig, ax = plt.subplots(figsize=(4.5, fig_h), dpi=200)
    fig.patch.set_facecolor("#F4F6FB")
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")
    ax.add_patch(
        FancyBboxPatch(
            (0.015, 0.01),
            0.97,
            0.98,
            boxstyle="round,pad=0.01,rounding_size=0.02",
            facecolor="#FFFFFF",
            edgecolor="#D0D7E2",
            linewidth=1.2,
            transform=ax.transAxes,
        )
    )
    title = f"{code} {name}  ·  20日表 {part}/2"
    ax.text(0.05, 0.965, title, transform=ax.transAxes, fontproperties=_fp(16, "bold"),
            color="#111827", ha="left", va="center")

    if part == 1:
        headers = ["日期", "股價", "獲利", "預警"]
        col_x = [0.10, 0.34, 0.58, 0.82]
    else:
        headers = ["日期", "溫度", "月乖離", "量排名"]
        col_x = [0.10, 0.36, 0.60, 0.84]

    y0, y1 = 0.925, 0.03
    row_h = (y0 - y1) / (n_rows + 1.2)
    for i, h in enumerate(headers):
        ax.text(col_x[i], y0 - row_h * 0.4, h, transform=ax.transAxes, fontproperties=_fp(14, "bold"),
                color="#4B5563", ha="center", va="center")
    ax.plot([0.04, 0.96], [y0 - row_h * 0.82, y0 - row_h * 0.82], color="#D1D5DB",
            linewidth=1.0, transform=ax.transAxes)

    for r, row in enumerate(rows):
        y = y0 - row_h * (r + 1.55)
        bg = "#EEF2FF" if r % 2 == 0 else "#FFFFFF"
        ax.add_patch(
            FancyBboxPatch(
                (0.03, y - row_h * 0.42),
                0.94,
                row_h * 0.84,
                boxstyle="square,pad=0",
                facecolor=bg,
                edgecolor="none",
                transform=ax.transAxes,
                zorder=0,
            )
        )
        date_s = _fmt_md(row.get("date"))
        if len(date_s) >= 5:
            date_s = date_s[-5:]
        profit = row.get("profit_pct")
        hl = str(row.get("高低") or "—")
        from decision_card_signals import display_alert_cell

        warn = display_alert_cell(str(row.get("預警") or "—"), hl)
        temp = _temp_num(row.get("溫度計"))
        bias = row.get("bias_monthly")
        volr = row.get("vol_rank_120")
        if part == 1:
            base = _CARD["white"]
            _, warn_fg = alert_cell_style(warn, base)
            nxt = rows[r + 1] if r + 1 < len(rows) else None
            prev_px = nxt.get("close") if nxt else None
            chip = quote_limit_chip_colors(
                quote_limit_side(
                    row.get("close"), prev_px, emerging=_card_is_emerging(card)
                )
            )
            close_txt = _fmt_num(row.get("close"), 2)
            close_fg = chip[1] if chip else _CARD["ink"]
            vals = [
                (date_s, _CARD["ink"], None),
                (close_txt, close_fg, chip),
                (_fmt_pct(profit), signed_pct_ink(profit), None),
                (warn, warn_fg, None),
            ]
        else:
            base = _CARD["white"]
            _, bias_fg = bias_cell_style(bias, base)
            _, vol_fg = vol_rank_cell_style(volr, base)
            vals = [
                (date_s, _CARD["ink"], None),
                (_fmt_num(temp, 0) if temp is not None else "—", temp_cell_style(temp, base)[1], None),
                (_fmt_pct(bias), bias_fg, None),
                (_fmt_num(volr, 0) if volr is not None else "—", vol_fg, None),
            ]
        for i, item in enumerate(vals):
            txt, color, chip = item
            if chip:
                bg, fg = chip
                fw, fh = float(fig.get_figwidth() or 4.5), float(fig.get_figheight() or 4.0)
                w = _glyph_w_pt(str(txt), 20, 800) / 72.0 / fw + 0.028
                hh = max(row_h * 0.62, 20 / 72.0 / fh + 0.01)
                ax.add_patch(
                    patches.Rectangle(
                        (col_x[i] - w / 2, y - hh / 2), w, hh,
                        facecolor=bg, edgecolor=bg, linewidth=0,
                        transform=ax.transAxes, zorder=1,
                    )
                )
                color = fg
            ax.text(col_x[i], y, txt, transform=ax.transAxes, fontproperties=_fp(20, "bold"),
                    color=color, ha="center", va="center", zorder=2)

    fig.savefig(save_path, dpi=200, bbox_inches="tight", pad_inches=0.06, facecolor=fig.get_facecolor())
    plt.close(fig)
    return save_path


def generate_card_image(stock_id: str, db_path: str = None, save_path: str = None) -> list:
    sid = str(stock_id).strip()
    engine = NavigatorEngine(db_path or get_db_path())
    card = engine.get_decision_card(sid, lookback=20)
    if card.get("error"):
        return []
    base = save_path or os.path.join(get_charts_dir(), f"{sid}_card.png")
    path = render_decision_card_png(card, base)
    return [path] if path else []


def render_stock_pack(stock_id: str, db_path: str = None, charts_dir: str = None, *, uid: str = "") -> dict:
    """看這檔：決策卡只算一次，介紹圖＋高低卡一次產出。導航／籌碼按按鈕才畫。"""
    sid = str(stock_id).strip()
    db_path = db_path or get_db_path()
    charts_dir = charts_dir or get_charts_dir()
    os.makedirs(charts_dir, exist_ok=True)
    engine = NavigatorEngine(db_path)
    card = engine.get_decision_card(sid, lookback=20)
    if not card.get("error"):
        try:
            from broker_points import attach_main_cost

            attach_main_cost(card, db_path, fetch=False)
        except Exception:
            pass
    if card.get("error"):
        return {
            "error": card.get("error"),
            "card": card,
            "glance": "",
            "cards": [],
            "chart": "",
            "chips": "",
        }
    ohlc = card.pop("_ohlc", None)
    tape = {}
    try:
        from chip_tape import build_tape

        tape = build_tape(db_path, sid) or {}
    except Exception:
        tape = {}
    glance = render_first_glance_png(
        sid, card, tape, unique_chart_path(charts_dir, sid, "glance", uid), db_path=db_path, ohlc=ohlc
    ) or ""
    card_path = render_decision_card_png(card, unique_chart_path(charts_dir, sid, "card", uid)) or ""
    # 導航圖／籌碼改按鈕才產，查股一次只出介紹圖＋決策卡。
    return {
        "card": card,
        "tape": tape,
        "glance": glance,
        "cards": [card_path] if card_path else [],
        "chart": "",
        "chips": "",
    }


def generate_card_with_chart(stock_id: str, db_path: str = None, charts_dir: str = None, *, uid: str = ""):
    sid = str(stock_id).strip()
    pack = render_stock_pack(sid, db_path, charts_dir, uid=uid)
    html = generate_decision_card(sid, db_path, lookback=20)
    return html, pack.get("cards") or [], pack.get("chart") or "", pack.get("glance") or ""
