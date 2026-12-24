# -*- coding: utf-8 -*-
"""測試隔離：預設沒有任何測試碰得到真正的生產庫。

WAYNE_DB_PATH 預設是 data/wayne_market.db，也就是 Render 上那顆真的庫。
在加上這層之前，任何測試呼叫 config.get_db_path() 都會直接寫上去；
而且先跑的測試建出一顆空 schema 之後，後面靠 os.path.isfile 判斷
「有沒有庫可用」的測試就會誤判成有，改成拿空庫去比對真實數字而失敗。

需要真實資料的測試請掛 @pytest.mark.production_db（或模組層 pytestmark），
沒有生產規模的庫時會明確 skip 而不是假裝通過。
"""
from __future__ import annotations

import os
import socket
import sqlite3
import sys
from functools import wraps

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

# 在任何 fixture 動手腳之前先記下真正的庫在哪。
_PROD_DB = (
    os.environ.get("WAYNE_DB_PATH")
    or os.environ.get("DB_PATH")
    or os.path.join(ROOT, "data", "wayne_market.db")
)

# 空 schema 大概幾百 KB；生產庫是好幾百 MB。門檻要遠高於空 schema。
MIN_PRODUCTION_BYTES = 50 * 1024 * 1024


def production_db_path() -> str:
    return _PROD_DB


def production_db_size() -> int:
    try:
        return os.path.getsize(_PROD_DB)
    except OSError:
        return 0


def has_production_db() -> bool:
    return production_db_size() >= MIN_PRODUCTION_BYTES


def require_production_db() -> str:
    """給仍用 os.path.isfile 判斷的舊測試：沒有生產庫就 skip，有就回傳路徑。"""
    if not has_production_db():
        pytest.skip(
            f"需要生產規模的庫（{_PROD_DB} 目前 {production_db_size()} bytes）"
        )
    return _PROD_DB


_getaddrinfo = socket.getaddrinfo
_connect = socket.socket.connect
_connect_ex = socket.socket.connect_ex


def pytest_configure(config):
    """收集期也離線，避免未列入個別 stub 的 HTTP、背景執行緒或 DNS 出網。"""
    guard = pytest.MonkeyPatch()
    config.add_cleanup(guard.undo)

    def check_host(host):
        if host not in (None, "", "localhost", "127.0.0.1", "::1"):
            raise OSError("離線測試禁止外網；真連線須標記 network")

    def local_addrinfo(host, *args, **kwargs):
        check_host(host)
        return _getaddrinfo(host, *args, **kwargs)

    def local_connect(connect):
        def wrapped(sock, address):
            if sock.family in (socket.AF_INET, socket.AF_INET6):
                check_host(address[0])
            return connect(sock, address)

        return wrapped

    guard.setattr(socket, "getaddrinfo", local_addrinfo)
    guard.setattr(socket.socket, "connect", local_connect(_connect))
    guard.setattr(socket.socket, "connect_ex", local_connect(_connect_ex))


@pytest.fixture(autouse=True)
def _allow_marked_network(request, monkeypatch):
    if request.node.get_closest_marker("network"):
        monkeypatch.setattr(socket, "getaddrinfo", _getaddrinfo)
        monkeypatch.setattr(socket.socket, "connect", _connect)
        monkeypatch.setattr(socket.socket, "connect_ex", _connect_ex)


@pytest.fixture(scope="session", autouse=True)
def _chart_font():
    # 分片後不可依賴前面先有一張波浪圖替 matplotlib 設定中文字型。
    from elliott_wave_engine import _ensure_cjk_font

    _ensure_cjk_font()


# 混合模組中直接啟動 Chromium 或畫情境圖的測試不走無瀏覽器快篩。
# _render、_render_portrait 是盤中與直式情境圖測試的共用出圖入口。
_RENDER_CALLS = frozenset({
    "sync_playwright", "render_scenario_layout", "render_scenario_forecast",
    "_render", "_render_portrait",
})


def pytest_collection_modifyitems(config, items):
    """每項恰有一個桶；production_db 是獨立維度，優先由真庫席執行。

    不恢復全域 per-test timeout（#501）。network 白名單仍只給真打外網的測。
    """
    from smoke_classify import smoke_bucket

    for item in items:
        buckets = [m for m in ("smoke", "render", "slow") if item.get_closest_marker(m)]
        if len(buckets) > 1:
            raise pytest.UsageError(f"{item.nodeid} 重複分片：{buckets}")
        if buckets:
            continue
        try:
            stem = item.path.stem
        except AttributeError:
            stem = str(item.fspath).rsplit("/", 1)[-1]
            if stem.endswith(".py"):
                stem = stem[:-3]
        bucket = smoke_bucket(stem)
        code = getattr(getattr(item, "obj", None), "__code__", None)
        if bucket == "smoke" and code and not _RENDER_CALLS.isdisjoint(code.co_names):
            bucket = "render"
        item.add_marker(bucket)


@pytest.fixture(autouse=True)
def _stub_isin_universe_offline(request, monkeypatch):
    """單元測不准打 isin.twse.com.tw：空庫 ensure_stock_directory 會連抓 3 頁，
    每頁 timeout=25 → 幾百個測累積就把 smoke 卡死 70 分＋（見 #501）。
    需要真抓的測掛 @pytest.mark.network。
    """
    if request.node.get_closest_marker("network"):
        yield
        return

    def _no_isin():
        return []

    monkeypatch.setattr("universe.fetch_isin_universe", _no_isin)
    monkeypatch.setattr("wayne_db.fetch_isin_universe", _no_isin, raising=False)
    yield


@pytest.fixture(scope="session")
def _month_bindings():
    """收集後掃一次既有別名；函式內才匯入者會直接拿到來源模組的 stub。"""
    import biaoke_walk

    original = biaoke_walk.fetch_stock_month
    return [
        (module, key)
        for module in tuple(sys.modules.values())
        if getattr(module, "__file__", None) and str(module.__file__).startswith(ROOT + os.sep)
        for key, value in vars(module).items()
        if value is original
    ]


@pytest.fixture(autouse=True)
def _stub_official_http_offline(request, monkeypatch, _month_bindings):
    """單元測不准真打 MOPS／證交所月表。

    查股／介紹圖會 asyncio.to_thread(ensure_stock_fundamentals) 或同步 ensure；
    SSL 握手卡住時 requests timeout 不生效，asyncio 關 loop 再等 default
    executor join 300s（CI smoke --durations 多支卡在 ~300／500／900s，
    總長 142→180 分被 cancel；本機 faulthandler 對質過）。
    需要真抓掛 @pytest.mark.network（含 production_db 路徑）。
    """
    if request.node.get_closest_marker("network"):
        yield
        return

    def _no_json(*_a, **_k):
        return []

    def _no_bytes(*_a, **_k):
        return b""

    # 月表補庫單元測傳入 mock session，須保留原解析與重試流程。
    import biaoke_walk
    import intraday_open_close_chart as intraday
    import requests

    original = biaoke_walk.fetch_stock_month

    @wraps(original)
    def offline_month(*args, **kwargs):
        if kwargs.get("session") is not None:
            return original(*args, **kwargs)
        return []

    for module, key in _month_bindings:
        monkeypatch.setattr(module, key, offline_month)
    # 當天走勢另有 STOCK_DAY 入口，斷網仍會重試並睡眠。保留測試注入的 HTTP。
    twse = intraday.fetch_official_twse
    real_get = requests.get

    def offline_twse(*args, **kwargs):
        if requests.get is not real_get:
            return twse(*args, **kwargs)
        return None

    monkeypatch.setattr(intraday, "fetch_official_twse", offline_twse)
    # 只擋下載層，保留 fetch_yahoo_minutes 的讀庫、合併及單測自訂下載器。
    monkeypatch.setattr("kline_hop._download_yahoo_minutes", _no_json)
    monkeypatch.setattr("fundamentals._get", _no_json)
    monkeypatch.setattr("fundamentals._get_bytes", _no_bytes)
    monkeypatch.setattr("fundamentals._post_form", _no_bytes)
    yield


@pytest.fixture(autouse=True)
def _stub_chips_http_offline(request, monkeypatch):
    """查名 hydrate 會補 T86。證交所 SSL 握手卡住時 timeout 不生效，
    smoke 停在 lookup_stocks 直到整職 25 分被取消。
    需要真抓掛 @pytest.mark.network。
    """
    if request.node.get_closest_marker("network"):
        yield
        return

    def _no_chips(*_a, **_k):
        return {}

    monkeypatch.setattr("chips.fetch_chips_for_date", _no_chips)
    yield


@pytest.fixture(autouse=True)
def _db_path_guard(request, tmp_path, monkeypatch):
    """未標記的測試一律導向臨時庫；標記的才拿到真的庫。"""
    for key in (
        "TELEGRAM_CHAT_ID",
        "TG_CHAT_ID",
        "WAYNE_FAMILY_CHAT_IDS",
        "WAYNE_BROTHER_CHAT_ID",
        "TELEGRAM_BOT_TOKEN",
        "TG_BOT_TOKEN",
        "WAYNE_ALLOWLIST_EMPTY_CLOSED",
    ):
        monkeypatch.delenv(key, raising=False)
    if request.node.get_closest_marker("production_db"):
        if not has_production_db():
            pytest.skip(
                f"需要生產規模的庫（{_PROD_DB} 目前 {production_db_size()} bytes）"
            )
        monkeypatch.setenv("WAYNE_DB_PATH", _PROD_DB)
        monkeypatch.delenv("DB_PATH", raising=False)
        yield
        return

    isolated = str(tmp_path / "isolated.db")
    monkeypatch.setenv("WAYNE_DB_PATH", isolated)
    monkeypatch.delenv("DB_PATH", raising=False)
    monkeypatch.setenv("WAYNE_SKIP_ETF_NAV_REFRESH", "1")
    # 選單等純邏輯測試會把預設庫字串直接傳給 sqlite，繞過 get_db_path()。
    default = os.path.join(ROOT, "data", "wayne_market.db")
    connect = sqlite3.connect

    @wraps(connect)
    def isolated_connect(database, *args, **kwargs):
        path = os.fsdecode(database)
        if kwargs.get("uri") and path.startswith("file:"):
            filename, sep, query = path[5:].partition("?")
            if os.path.abspath(filename) == default:
                database = f"file:{isolated}{sep}{query}"
        elif os.path.abspath(path) == default:
            database = isolated
        return connect(database, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", isolated_connect)
    yield


@pytest.fixture()
def production_db(request):
    """給 pytest 風格測試直接取路徑用；unittest.TestCase 請用模組層 pytestmark。"""
    if not request.node.get_closest_marker("production_db"):
        pytest.skip("此測試未標記 production_db")
    return _PROD_DB
