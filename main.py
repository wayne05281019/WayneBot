"""
main.py - WayneBot 統一啟動入口

- Render / Docker 常駐：python main.py
  提供 :PORT/health，並啟動 Telegram 互動 Bot。
- 一次性盤後排程（GitHub Actions）：python main.py --once
"""

import logging
import os
import sqlite3
import sys
import threading
import time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from config import (
    daily_scheduler_enabled,
    get_port,
    get_telegram_token,
    is_once_mode,
    render_lite_boot,
    skip_chart_warmup,
    skip_telegram_polling,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
# httpx 預設 INFO 會把 Bot token 印在 getUpdates URL 裡
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logger = logging.getLogger("WayneBot")

_PROCESS_STARTED_AT = time.time()
_HEALTH_DATA_CACHE: dict = {"at": 0.0, "payload": None}
_HEALTH_DATA_TTL_S = 45.0
_HEALTH_DATA_LAST_OK: dict = {"payload": None}
_HEALTH_LIVE_LAST_OK: dict = {"snapshot": None}
_HEALTH_PAYLOAD_LAST_OK: dict = {}
_HEALTH_SUMMARY_CACHE: dict = {
    "coverage": {"at": 0.0, "payload": None},
    "freshness": {"at": 0.0, "payload": None},
    "hygiene": {"at": 0.0, "payload": None},
}
_HEALTH_SUMMARY_TTL_S = 25.0
_HEALTH_TX_TTL_S = 25.0
_HEALTH_TX_CACHE: dict = {"path": "", "at": 0.0, "payload": None}
_HEALTH_RO_TIMEOUT_S = 0.4
_HEALTH_BUSY_MS = 400
_HEALTH_REQUIRED_KEYS = (
    "git_sha",
    "booting",
    "uptime_s",
    "serving",
    "ok",
    "db_ok",
    "data_ok",
    "polling_alive",
    "disk_ok",
    "busy_gate",
    "fugle_auth_revoked",
    "latest_complete",
    "cap",
)
# 開機強制種飆大底圖的狀態（失敗不准吞；/health 要看得到）
_BIAOKE_SEED_STATUS: dict = {
    "biaoke_seed_ok": None,
    "biaoke_seed_n": 0,
    "biaoke_seed_source": "",
    "biaoke_seed_error": "",
    "biaoke_seed_steps": [],
    "biaoke_seed_at": "",
    "private_n": 0,
    "private_merged_tables": 0,
    "biaoke_ingest_ok": None,
    "biaoke_ingest_error": "",
}


def _boot_grace_seconds() -> int:
    """冷啟動抓 Release DB 期間不算故障（Render 會重啟，重啟只會更慢）。"""
    import os

    try:
        return max(0, int(os.getenv("WAYNE_BOOT_GRACE_SECONDS", "600")))
    except ValueError:
        return 600


def _uptime_seconds() -> float:
    return max(0.0, time.time() - _PROCESS_STARTED_AT)


def _code_revision() -> str:
    """Render／GHA 會注入 commit；用來確認常駐是不是還停在舊版。"""
    for key in ("RENDER_GIT_COMMIT", "GITHUB_SHA"):
        raw = (os.getenv(key) or "").strip()
        if raw:
            return raw[:40]
    return ""


def _in_boot_grace() -> bool:
    return _uptime_seconds() < _boot_grace_seconds()


def _health_readonly_uri(db_path: str) -> str:
    raw = str(db_path or "")
    if raw == ":memory:" or raw.startswith(":memory:"):
        return raw
    if raw.startswith("file:"):
        if "mode=" not in raw:
            raw = raw + ("&" if "?" in raw else "?") + "mode=ro"
        return raw
    return Path(raw).resolve().as_uri() + "?mode=ro"


def connect_health_readonly(db_path: str, timeout: float = _HEALTH_RO_TIMEOUT_S) -> sqlite3.Connection:
    """健檢讀庫：唯讀短逾時。寫鎖時快速拋錯，不准把 /health 卡超過 1 秒。"""
    uri = _health_readonly_uri(db_path)
    if uri == ":memory:" or uri.startswith(":memory:"):
        con = sqlite3.connect(uri, timeout=timeout)
    else:
        con = sqlite3.connect(uri, uri=True, timeout=timeout)
    con.execute(f"PRAGMA busy_timeout={int(_HEALTH_BUSY_MS)}")
    con.execute("PRAGMA query_only=ON")
    return con


def _health_locked_error(exc: BaseException) -> bool:
    msg = str(exc).lower()
    return "locked" in msg or "busy" in msg


def _health_db_ok_short(db_path: str) -> bool:
    """SELECT 1 短逾時；寫鎖拋 OperationalError 給上層改吃上次成功快取。"""
    path = str(db_path or "").strip()
    if not path or not os.path.isfile(path):
        return False
    try:
        if os.path.getsize(path) < 1:
            return False
    except OSError:
        return False
    try:
        with open(path, "rb") as fh:
            head = fh.read(16)
    except OSError:
        return False
    if not head.startswith(b"SQLite format 3"):
        return False
    try:
        con = connect_health_readonly(path)
        try:
            con.execute("SELECT name FROM sqlite_master LIMIT 1").fetchone()
        finally:
            con.close()
        return True
    except sqlite3.OperationalError as exc:
        if _health_locked_error(exc):
            raise
        return False
    except sqlite3.Error:
        return False


def _last_known_db_ok(live: dict, live_last: dict) -> bool:
    """鎖表時沿用上次真實查詢；從未成功過不准硬寫 True。"""
    if "db_ok" in (live or {}) and live.get("db_ok") is not None:
        return bool(live.get("db_ok"))
    if "db_ok" in (live_last or {}) and live_last.get("db_ok") is not None:
        return bool(live_last.get("db_ok"))
    return False


def _health_summary_cached(kind: str, loader, db_path: str = ""):
    """coverage／freshness／hygiene：依庫路徑 25 秒快取；撞鎖優先吐上次、沒快取就拋錯。"""
    now = time.time()
    cache_key = f"{kind}::{db_path or ''}"
    slot = _HEALTH_SUMMARY_CACHE.setdefault(cache_key, {"at": 0.0, "payload": None})
    if slot.get("payload") is not None and (now - float(slot.get("at") or 0)) < _HEALTH_SUMMARY_TTL_S:
        return slot["payload"]
    try:
        val = loader()
    except sqlite3.OperationalError as exc:
        if _health_locked_error(exc):
            if slot.get("payload") is not None:
                return slot["payload"]
            raise
        raise
    slot["payload"] = val
    slot["at"] = now
    return val


def _health_lock_fallback_payload(live: dict) -> dict:
    """寫庫鎖住時 1 秒內回 200：沿用上次成功欄位，缺的用安全預設補齊。"""
    last = dict(_HEALTH_PAYLOAD_LAST_OK or {})
    live_last = _HEALTH_LIVE_LAST_OK.get("snapshot") or {}
    data_last = _HEALTH_DATA_LAST_OK.get("payload") or {}
    payload = {
        "service": "WayneBot",
        "serving": True,
        "booting": live.get("booting", False),
        "uptime_s": live.get("uptime_s"),
        "boot_grace_s": _boot_grace_seconds(),
        "git_sha": _code_revision(),
        "ok": True,
        "status": "healthy",
        "db_ok": _last_known_db_ok(live, live_last),
        "db_locked": True,
        "data_ok": data_last.get("data_ok"),
        "polling_alive": live_last.get("polling_alive"),
        "disk_ok": last.get("disk_ok"),
        "busy_gate": last.get("busy_gate"),
        "fugle_auth_revoked": last.get("fugle_auth_revoked", False),
        "latest_complete": data_last.get("latest_complete") or last.get("latest_complete") or "",
        "cap": data_last.get("cap") or last.get("cap") or "",
        "serving_reasons": [],
    }
    for key in _HEALTH_REQUIRED_KEYS:
        if key not in payload:
            payload[key] = last.get(key)
        if payload.get(key) is None and key in last:
            payload[key] = last[key]
    payload["serving"] = True
    payload["ok"] = True
    payload["status"] = "healthy"
    payload["uptime_s"] = live.get("uptime_s")
    payload["booting"] = live.get("booting", False)
    payload["git_sha"] = _code_revision()
    if "polling_alive" in (live or {}):
        payload["polling_alive"] = live.get("polling_alive")
    return payload


def _health_polling_fields(db_path: str) -> tuple:
    """健檢心跳：同一條短逾時唯讀連線。寫鎖拋 OperationalError。"""
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo

    from config import taipei_now
    from ops_watchdog import HEARTBEAT_POLLING, _POLLING_STALE_SECONDS

    try:
        con = connect_health_readonly(db_path)
        try:
            row = con.execute(
                "SELECT beat_at FROM ops_heartbeat WHERE kind=?",
                (str(HEARTBEAT_POLLING),),
            ).fetchone()
        finally:
            con.close()
    except sqlite3.OperationalError as exc:
        if _health_locked_error(exc):
            raise
        return None, None
    except sqlite3.Error:
        return None, None
    if not row or not row[0]:
        return None, None
    try:
        raw = str(row[0]).strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        beat = datetime.fromisoformat(raw)
    except ValueError:
        return None, None
    tw = ZoneInfo("Asia/Taipei")
    if beat.tzinfo is None:
        beat = beat.replace(tzinfo=timezone.utc)
    ref = taipei_now()
    if getattr(ref, "tzinfo", None) is None:
        ref = ref.replace(tzinfo=tw)
    else:
        ref = ref.astimezone(tw)
    age = max(0.0, (ref - beat.astimezone(tw)).total_seconds())
    return age <= float(_POLLING_STALE_SECONDS), age


def _liveness_snapshot() -> dict:
    """行程能不能服務：庫可讀、輪詢心跳沒過舊。資料新鮮度不列入。

    庫檢查必須便宜（SELECT 1）。不准 PRAGMA quick_check——會卡過 Render 5s。
    """
    from config import get_db_path

    db_path = get_db_path()
    detail = {"uptime_s": round(_uptime_seconds(), 1), "booting": _in_boot_grace()}

    db_ok = False
    db_locked = False
    try:
        # 先走 0.4s 唯讀短逾時，確認不卡寫鎖；通過後才呼叫 db_liveness_ok。
        # db_liveness_ok 在 import_health 不收 timeout，鎖表時不准讓它等 1s。
        db_ok = bool(_health_db_ok_short(db_path))
        if db_ok:
            from import_health import db_liveness_ok

            db_ok = bool(db_liveness_ok(db_path, min_bytes=1))
    except sqlite3.OperationalError as exc:
        if _health_locked_error(exc):
            db_locked = True
            prev = _HEALTH_LIVE_LAST_OK.get("snapshot") or {}
            db_ok = _last_known_db_ok({}, prev)
        else:
            detail["db_error"] = str(exc)
    except Exception as exc:
        detail["db_error"] = str(exc)
    detail["db_ok"] = db_ok
    detail["db_locked"] = db_locked

    polling = None
    if db_locked:
        prev = _HEALTH_LIVE_LAST_OK.get("snapshot") or {}
        polling = prev.get("polling_alive")
        detail["polling_age_s"] = prev.get("polling_age_s")
    else:
        try:
            polling, age = _health_polling_fields(db_path)
            detail["polling_age_s"] = age
        except sqlite3.OperationalError as exc:
            if _health_locked_error(exc):
                db_locked = True
                prev = _HEALTH_LIVE_LAST_OK.get("snapshot") or {}
                polling = prev.get("polling_alive")
                detail["polling_age_s"] = prev.get("polling_age_s")
                detail["db_ok"] = _last_known_db_ok({"db_ok": db_ok}, prev)
            else:
                polling = None
        except sqlite3.Error:
            polling = None
        except Exception:
            pass
    if db_locked:
        detail["db_locked"] = True
    detail["polling_alive"] = polling

    # 只有「確定壞了」才算不能服務：庫讀不到，或輪詢曾經活著但心跳已停。
    serving = True
    reasons = []
    if db_locked:
        serving = True
        reasons = []
    else:
        if not db_ok:
            serving = False
            reasons.append("資料庫無法讀取")
        if polling is False:
            serving = False
            reasons.append("Telegram 輪詢心跳過舊")
        if not serving and _in_boot_grace():
            serving = True
            reasons = [f"啟動中（{int(_uptime_seconds())}s）：{'／'.join(reasons)}"]
    detail["serving"] = serving
    detail["serving_reasons"] = reasons
    if not db_locked:
        _HEALTH_LIVE_LAST_OK["snapshot"] = {
            "db_ok": db_ok,
            "polling_alive": polling,
            "polling_age_s": detail.get("polling_age_s"),
            "serving": serving,
        }
    return detail


def _cheap_health_data() -> dict:
    """給 /health 的資料欄：只查最新完整日，禁止跑整份 automation audit。

    Render 健檢只有幾秒；#148 在 boot 中呼叫 health_payload() 會掃全庫，
    SQLite 又跟啟動融合搶鎖，部署就被判 update_failed，話筒整段 502。
    """
    now = time.time()
    cached = _HEALTH_DATA_CACHE.get("payload")
    if cached is not None and (now - float(_HEALTH_DATA_CACHE.get("at") or 0)) < _HEALTH_DATA_TTL_S:
        return cached
    from config import fuse_end_date, get_db_path
    from import_health import latest_complete_quote_date

    path = get_db_path()
    try:
        probe = connect_health_readonly(path)
        try:
            probe.execute("SELECT name FROM sqlite_master LIMIT 1").fetchone()
        finally:
            probe.close()
    except sqlite3.OperationalError as exc:
        if _health_locked_error(exc):
            last = _HEALTH_DATA_LAST_OK.get("payload")
            if last is not None:
                _HEALTH_DATA_CACHE["at"] = now
                _HEALTH_DATA_CACHE["payload"] = last
                return last
            raise
        last = _HEALTH_DATA_LAST_OK.get("payload")
        if last is not None:
            _HEALTH_DATA_CACHE["at"] = now
            _HEALTH_DATA_CACHE["payload"] = last
            return last
        cap = str(fuse_end_date() or "").replace("-", "")[:8]
        out = {
            "data_ok": None,
            "cap": cap,
            "latest_complete": "",
            "reasons": [],
            "biaoke_n": 0,
            "biaoke_replies": 0,
            "biaoke_latest_id": "",
            "biaoke_latest_at": "",
            "tx_15_n": 0,
            "tx_zip_n": 0,
            "tx_15_from": "",
            "tx_15_to": "",
            "tx_night_n": 0,
            "tx_night_high": "",
            "tx_night_low": "",
            "tx_night_date": "",
        }
        _HEALTH_DATA_CACHE["at"] = now
        _HEALTH_DATA_CACHE["payload"] = out
        return out
    except Exception:
        last = _HEALTH_DATA_LAST_OK.get("payload")
        if last is not None:
            _HEALTH_DATA_CACHE["at"] = now
            _HEALTH_DATA_CACHE["payload"] = last
            return last
        cap = str(fuse_end_date() or "").replace("-", "")[:8]
        out = {
            "data_ok": None,
            "cap": cap,
            "latest_complete": "",
            "reasons": [],
            "biaoke_n": 0,
            "biaoke_replies": 0,
            "biaoke_latest_id": "",
            "biaoke_latest_at": "",
            "tx_15_n": 0,
            "tx_zip_n": 0,
            "tx_15_from": "",
            "tx_15_to": "",
            "tx_night_n": 0,
            "tx_night_high": "",
            "tx_night_low": "",
            "tx_night_date": "",
        }
        _HEALTH_DATA_CACHE["at"] = now
        _HEALTH_DATA_CACHE["payload"] = out
        return out
    try:
        latest = str(latest_complete_quote_date(path) or "").replace("-", "")[:8]
    except sqlite3.OperationalError as exc:
        if _health_locked_error(exc):
            raise
        last = _HEALTH_DATA_LAST_OK.get("payload")
        if last is not None:
            _HEALTH_DATA_CACHE["at"] = now
            _HEALTH_DATA_CACHE["payload"] = last
            return last
        latest = ""
    except sqlite3.Error:
        last = _HEALTH_DATA_LAST_OK.get("payload")
        if last is not None:
            _HEALTH_DATA_CACHE["at"] = now
            _HEALTH_DATA_CACHE["payload"] = last
            return last
        latest = ""
    cap = str(fuse_end_date() or "").replace("-", "")[:8]
    data_ok = bool(latest and cap and latest >= cap)
    reasons = []
    if not latest:
        reasons.append("尚無完整日K")
    elif cap and latest < cap:
        reasons.append(f"最新完整日 {latest} 落後基準 {cap}")
    out = {
        "data_ok": data_ok,
        "cap": cap,
        "latest_complete": latest,
        "reasons": reasons,
        "biaoke_n": 0,
        "biaoke_replies": 0,
        "biaoke_latest_id": "",
        "biaoke_latest_at": "",
        "tx_15_n": 0,
        "tx_zip_n": 0,
        "tx_15_from": "",
        "tx_15_to": "",
        "tx_night_n": 0,
        "tx_night_high": "",
        "tx_night_low": "",
        "tx_night_date": "",
    }
    try:
        conn = connect_health_readonly(path)
        try:
            hit = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='biaoke_posts'"
            ).fetchone()
            if hit:
                out["biaoke_n"] = int(
                    (
                        conn.execute(
                            "SELECT COUNT(*) FROM biaoke_posts "
                            "WHERE IFNULL(kind,'post')!='reply'"
                        ).fetchone()
                        or [0]
                    )[0]
                    or 0
                )
                out["biaoke_replies"] = int(
                    (
                        conn.execute(
                            "SELECT COUNT(*) FROM biaoke_posts WHERE kind='reply'"
                        ).fetchone()
                        or [0]
                    )[0]
                    or 0
                )
                latest_post = conn.execute(
                    "SELECT id, date, time FROM biaoke_posts "
                    "ORDER BY date DESC, time DESC, id DESC LIMIT 1"
                ).fetchone()
                if latest_post:
                    out["biaoke_latest_id"] = str(latest_post[0] or "")
                    day = str(latest_post[1] or "").strip()
                    hm = str(latest_post[2] or "").strip()
                    out["biaoke_latest_at"] = (day + " " + hm).strip()
        finally:
            conn.close()
    except sqlite3.OperationalError as exc:
        if _health_locked_error(exc):
            raise
    except Exception:
        pass
    try:
        from taifex_ticks import tx_health_stats

        tx_now = time.time()
        tx_hit = _HEALTH_TX_CACHE
        if (
            tx_hit.get("payload") is not None
            and tx_hit.get("path") == path
            and (tx_now - float(tx_hit.get("at") or 0)) < _HEALTH_TX_TTL_S
        ):
            out.update(tx_hit["payload"])
        else:
            guard = connect_health_readonly(path)
            try:
                guard.execute("SELECT 1").fetchone()
            finally:
                guard.close()
            stats = tx_health_stats(path)
            _HEALTH_TX_CACHE["path"] = path
            _HEALTH_TX_CACHE["at"] = tx_now
            _HEALTH_TX_CACHE["payload"] = dict(stats)
            out.update(stats)
    except sqlite3.OperationalError as exc:
        if _health_locked_error(exc):
            last = _HEALTH_DATA_LAST_OK.get("payload")
            if last is not None:
                out.update({k: last.get(k, out.get(k)) for k in (
                    "tx_15_n", "tx_zip_n", "tx_15_from", "tx_15_to",
                    "tx_night_n", "tx_night_high", "tx_night_low", "tx_night_date",
                )})
            else:
                raise
    except Exception:
        pass
    # 私人本列數（合計，不含 uid／內容）——換庫後要看得出有沒有從 corrupt 救回
    try:
        from db_recover import private_row_total

        out["private_n"] = int(private_row_total(path) or 0)
    except Exception:
        out["private_n"] = int(_BIAOKE_SEED_STATUS.get("private_n") or 0)
    _HEALTH_DATA_CACHE["at"] = now
    _HEALTH_DATA_CACHE["payload"] = out
    _HEALTH_DATA_LAST_OK["payload"] = out
    return out


def _tw_market_fields(db_ok: bool) -> dict:
    """台北今日是否休市＋台股盤別。庫不可讀時只看週末與種子，健檢不准順手建庫。"""
    try:
        from config import get_db_path
        from fugle_client import market_clock
        from tw_holidays import lookup_tw_session

        path = str(get_db_path() or "")

        def is_open(day):
            return lookup_tw_session(day.strftime("%Y%m%d"), path)["kind"] == "open"

        clock = market_clock(_taipei_now(), is_open if db_ok else None)
        return {"tw_closed_today": not clock["trading_day"], "tw_market_phase": clock["tw"]}
    except Exception:
        return {"tw_closed_today": False, "tw_market_phase": "unknown"}


def _live_cache_counts() -> dict:
    """即時報價／QuoteBus 快取筆數。只看已載入的模組，健檢不准為此 import 或建 bus。"""
    out = {"quotes": 0, "rings": 0, "ws_latest": 0}
    try:
        bus = getattr(sys.modules.get("terminal_v2_api"), "_BUS", None)
        if bus is not None:
            out["quotes"] = len(bus.quotes._data)
            out["rings"] = len(bus.rings)
        fugle = sys.modules.get("fugle_client")
        if fugle is not None:
            out["ws_latest"] = len(fugle.STREAM._latest)
    except Exception:
        pass
    return out


class HealthHandler(BaseHTTPRequestHandler):
    def _json(self, code: int, payload: dict) -> None:
        import json

        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except BrokenPipeError:
            pass

    def _serve_health_locked(self, live: dict) -> None:
        payload = _health_lock_fallback_payload(live)
        try:
            from disk_guard import disk_health_fields

            payload.update(disk_health_fields())
        except Exception as exc:
            payload.setdefault("disk_ok", None)
            payload["disk_alert"] = "unknown"
            payload["disk_alert_zh"] = f"磁碟用量讀不到：{exc}"
        try:
            from fugle_client import health_flags

            payload.update(health_flags())
        except Exception:
            payload.setdefault("fugle_auth_revoked", False)
        payload["serving"] = True
        payload["ok"] = True
        payload["status"] = "healthy"
        payload["db_locked"] = True
        self._json(200, payload)

    def _serve_live_scenario(self, route: str) -> None:
        from live_scenario_terminal import (
            build_init,
            cached_tick,
            page_html,
            presented_token,
            resolve_query,
            token_matches,
        )

        if route.startswith("/live/terminal"):
            tail = route[len("/live/terminal"):].strip("/")
            sid = tail.split("/")[0] if tail else ""
            body = page_html(sid).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except BrokenPipeError:
                pass
            return
        if not token_matches(presented_token(self.headers)):
            self._json(401, {"error": "unauthorized"})
            return
        parts = [p for p in route.split("/") if p]
        # api / live-scenario / <id> / init|tick
        if len(parts) < 4 or parts[0] != "api" or parts[1] != "live-scenario":
            self._json(404, {"error": "not_found"})
            return
        sid, action = parts[2], parts[3]
        if action == "lookup":
            from urllib.parse import parse_qs, urlparse

            from config import get_db_path

            q = (parse_qs(urlparse(self.path).query).get("q") or [""])[0]
            found = resolve_query(str(get_db_path() or ""), q)
            if not found:
                self._json(404, {"error": "not_found"})
                return
            self._json(200, {"stock_id": found})
            return
        if action == "init":
            try:
                from config import get_db_path

                path = str(get_db_path() or "")
                view = build_init(path, sid)
            except Exception:
                path = ""
                view = None
            if not view:
                self._json(404, {"error": "no_view"})
                return
            from terminal_composite import compose

            self._json(200, compose(path, sid, view).to_dict())
            return
        if action == "tick":
            def _fetch():
                from config import get_db_path
                from live_scenario_terminal import load_tick
                from terminal_composite import stage2_tick_fields

                path = str(get_db_path() or "")
                return stage2_tick_fields(path, sid, load_tick(sid, path))

            self._json(200, cached_tick(sid, _fetch))
            return
        self._json(404, {"error": "not_found"})

    def _serve_sector_heatmap(self) -> None:
        from urllib.parse import parse_qs, urlparse

        from live_scenario_terminal import presented_token, token_matches

        if not token_matches(presented_token(self.headers)):
            self._json(401, {"error": "unauthorized"})
            return
        from config import get_db_path
        from sector_heatmap_live import build_heatmap, cached_heatmap

        query = parse_qs(urlparse(self.path).query)
        mode = (query.get("mode") or ["official"])[0]
        tab = (query.get("tab") or ["全部"])[0]
        path = str(get_db_path() or "")

        def _fetch():
            return build_heatmap(path, mode=mode, tab=tab)

        self._json(200, cached_heatmap(f"{mode}|{tab}", _fetch))

    def do_GET(self):
        route = self.path.split("?")[0]
        if route == "/api/v2/symbols":
            from terminal_v2_api import handle_symbols
            return handle_symbols(self)
        if route in ("/api/v2/live-tick", "/api/v2/watchlist-quotes"):
            from terminal_v2_api import handle_live_request
            return handle_live_request(self, route)
        if route == "/terminal-v2" or route.startswith(("/terminal-v2/", "/api/v2/")):
            from terminal_v2_api import handle_request

            handle_request(self, route)
            return
        if route.startswith("/live/terminal") or route.startswith("/api/live-scenario/"):
            self._serve_live_scenario(route)
            return
        if route == "/api/live-sector-heatmap":
            self._serve_sector_heatmap()
            return
        if route == "/live":
            body = b'{"live":true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except BrokenPipeError:
                pass
            return
        if route in ("/", "/health"):
            import json

            live = _liveness_snapshot()
            if live.get("db_locked"):
                self._serve_health_locked(live)
                return
            payload = {
                "service": "WayneBot",
                "serving": live.get("serving", False),
                "booting": live.get("booting", False),
                "uptime_s": live.get("uptime_s"),
                "boot_grace_s": _boot_grace_seconds(),
                "git_sha": _code_revision(),
                "update": "更新完成",
                "update_note": "",
                "stt_ok": False,
                "biaoke_live_ok": False,
                "cmoney_ok": False,
                "cmoney_comment_http": 0,
                "biaoke_n": 0,
                "biaoke_replies": 0,
                "biaoke_latest_id": "",
                "biaoke_latest_at": "",
                "tx_15_n": 0,
                "tx_zip_n": 0,
                "tx_15_from": "",
                "tx_15_to": "",
                "tx_night_n": 0,
                "tx_night_high": "",
                "tx_night_low": "",
                "tx_night_date": "",
                "db_ok": live.get("db_ok"),
                "polling_alive": live.get("polling_alive"),
                "polling_age_s": live.get("polling_age_s"),
                "serving_reasons": live.get("serving_reasons") or [],
                # 碟滿早警：欄位露出 free／警訊；不准因此把 /health 變 503（會空轉重開）
                "disk_free_mb": None,
                "disk_used_mb": None,
                "disk_total_mb": None,
                "disk_min_free_mb": None,
                "disk_target_free_mb": None,
                "disk_ok": None,
                "disk_alert": "unknown",
                "disk_alert_zh": "",
                "biaoke_seed_ok": _BIAOKE_SEED_STATUS.get("biaoke_seed_ok"),
                "biaoke_seed_n": int(_BIAOKE_SEED_STATUS.get("biaoke_seed_n") or 0),
                "biaoke_seed_source": str(
                    _BIAOKE_SEED_STATUS.get("biaoke_seed_source") or ""
                ),
                "biaoke_seed_error": str(
                    _BIAOKE_SEED_STATUS.get("biaoke_seed_error") or ""
                ),
                "biaoke_seed_at": str(_BIAOKE_SEED_STATUS.get("biaoke_seed_at") or ""),
                "private_n": int(_BIAOKE_SEED_STATUS.get("private_n") or 0),
                "private_merged_tables": int(
                    _BIAOKE_SEED_STATUS.get("private_merged_tables") or 0
                ),
                "biaoke_ingest_ok": _BIAOKE_SEED_STATUS.get("biaoke_ingest_ok"),
                "biaoke_ingest_error": str(
                    _BIAOKE_SEED_STATUS.get("biaoke_ingest_error") or ""
                ),
            }
            try:
                from disk_guard import disk_health_fields

                payload.update(disk_health_fields())
            except Exception as exc:
                payload["disk_alert"] = "unknown"
                payload["disk_alert_zh"] = f"磁碟用量讀不到：{exc}"
            try:
                from fugle_client import health_flags

                payload.update(health_flags())
            except Exception:
                payload.update(fugle_configured=False, fugle_ws_connected=False,
                               quote_primary_source="fallback_yahoo_mis")
            try:
                from fugle_client import limiter_tripped

                payload["fugle_limiter_tripped"] = limiter_tripped()
            except Exception:
                payload["fugle_limiter_tripped"] = False
            payload.update(_tw_market_fields(bool(live.get("db_ok"))))
            payload["live_cache"] = _live_cache_counts()
            try:
                from phone_update import phone_health_fields

                payload.update(phone_health_fields(_code_revision()))
            except Exception:
                payload["update"] = "更新完成"
                payload["update_note"] = str(payload.get("update_note") or "")
            # 波浪位階最後一次流水線結果（只讀小 JSON，不准拖死健檢）
            try:
                from biaoke_level_learn import read_teach_last_fail
                from config import get_db_path

                tlf = read_teach_last_fail(str(get_db_path() or ""))
                payload["teach_last_ok"] = tlf.get("ok")
                payload["teach_last_at"] = str(tlf.get("at") or "")
                payload["teach_last_bits"] = list(tlf.get("fail_bits") or [])[:3]
                payload["teach_last_codes"] = [
                    str((f or {}).get("code") or "")
                    for f in (tlf.get("fails") or [])[:4]
                    if f
                ]
            except Exception:
                payload["teach_last_ok"] = None
                payload["teach_last_at"] = ""
                payload["teach_last_bits"] = []
                payload["teach_last_codes"] = []
            # 庫還沒可讀才略過資料欄。可讀時用便宜查詢填 latest_complete，
            # 絕不在健檢路徑跑 run_automation_audit（會超過 Render 5s）。
            if live.get("booting") and not live.get("db_ok"):
                payload["data_ok"] = None
                payload["cap"] = ""
                payload["latest_complete"] = ""
                payload["reasons"] = []
            else:
                try:
                    data = _cheap_health_data()
                    payload["data_ok"] = data.get("data_ok")
                    payload["cap"] = data.get("cap") or ""
                    payload["latest_complete"] = data.get("latest_complete") or ""
                    try:
                        from config import get_db_path
                        from intraday_coverage import intraday_coverage_summary

                        payload["intraday_coverage"] = _health_summary_cached(
                            "coverage",
                            lambda: intraday_coverage_summary(
                                str(get_db_path() or ""),
                                target_date=str(payload.get("latest_complete") or "") or None,
                            ),
                            str(get_db_path() or ""),
                        )
                    except sqlite3.OperationalError as exc:
                        if _health_locked_error(exc):
                            raise
                        payload["intraday_coverage"] = {
                            "latest_date": None, "raw_max_minute_date": None,
                            "symbols_30m": 0, "symbols_60m": 0,
                            "core_missing_30m": 0, "core_missing_60m": 0,
                            "scanner_top10_expected": 0,
                            "scanner_top10_covered_30m": 0, "scanner_top10_covered_60m": 0,
                            "last_refresh_at": None, "missing_symbols_count": 0,
                        }
                    except Exception:
                        payload["intraday_coverage"] = {
                            "latest_date": None, "raw_max_minute_date": None,
                            "symbols_30m": 0, "symbols_60m": 0,
                            "core_missing_30m": 0, "core_missing_60m": 0,
                            "scanner_top10_expected": 0,
                            "scanner_top10_covered_30m": 0, "scanner_top10_covered_60m": 0,
                            "last_refresh_at": None, "missing_symbols_count": 0,
                        }
                    try:
                        from config import get_db_path
                        from intraday_coverage import table_freshness_summary

                        payload["table_freshness"] = _health_summary_cached(
                            "freshness",
                            lambda: table_freshness_summary(str(get_db_path() or "")),
                            str(get_db_path() or ""),
                        )
                    except sqlite3.OperationalError as exc:
                        if _health_locked_error(exc):
                            raise
                        payload["table_freshness"] = {
                            "daily_sector_flow_max_date": None,
                            "disposition_table_exists": False,
                            "disposition_max_end_date": None,
                            "ex_rights_official_max_date": None,
                            "shadow_live_days_count": 0,
                            "scanner_live_days_count": 0,
                        }
                    except Exception:
                        payload["table_freshness"] = {
                            "daily_sector_flow_max_date": None,
                            "disposition_table_exists": False,
                            "disposition_max_end_date": None,
                            "ex_rights_official_max_date": None,
                            "shadow_live_days_count": 0,
                            "scanner_live_days_count": 0,
                        }
                    payload["reasons"] = list(data.get("reasons") or [])
                    payload["biaoke_n"] = int(data.get("biaoke_n") or 0)
                    payload["biaoke_replies"] = int(data.get("biaoke_replies") or 0)
                    payload["biaoke_latest_id"] = str(
                        data.get("biaoke_latest_id") or ""
                    )
                    payload["biaoke_latest_at"] = str(
                        data.get("biaoke_latest_at") or ""
                    )
                    payload["tx_15_n"] = int(data.get("tx_15_n") or 0)
                    payload["tx_zip_n"] = int(data.get("tx_zip_n") or 0)
                    payload["tx_15_from"] = str(data.get("tx_15_from") or "")
                    payload["tx_15_to"] = str(data.get("tx_15_to") or "")
                    payload["tx_night_n"] = int(data.get("tx_night_n") or 0)
                    payload["tx_night_high"] = str(data.get("tx_night_high") or "")
                    payload["tx_night_low"] = str(data.get("tx_night_low") or "")
                    payload["tx_night_date"] = str(data.get("tx_night_date") or "")
                    if data.get("private_n") is not None:
                        payload["private_n"] = int(data.get("private_n") or 0)
                except sqlite3.OperationalError as exc:
                    if _health_locked_error(exc):
                        self._serve_health_locked({**live, "db_locked": True})
                        return
                    payload["data_ok"] = False
                    payload["data_error"] = str(exc)
                except Exception as e:
                    payload["data_ok"] = False
                    payload["data_error"] = str(e)
            try:
                # 殘閘逾時／離窗：健檢週期清狀態檔放行話筒（不打 TG，免拖死 /health）。
                from busy_window_notice import (
                    is_busy_window_active,
                    reclaim_stale_busy_notices_throttled,
                )
                from config import get_db_path

                reclaim_stale_busy_notices_throttled(db_path=str(get_db_path() or ""))
                payload["busy_gate"] = bool(
                    is_busy_window_active(
                        db_path=str(get_db_path() or ""), reclaim_stale=False
                    )
                )
            except Exception:
                payload["busy_gate"] = None
            try:
                from voice_stt import stt_configured

                payload["stt_ok"] = bool(stt_configured())
            except Exception:
                payload["stt_ok"] = False
            try:
                from biaoke_live import live_configured

                payload["biaoke_live_ok"] = bool(live_configured())
            except Exception:
                payload["biaoke_live_ok"] = False
            try:
                from config import get_cmoney_auth_token

                payload["cmoney_ok"] = bool(get_cmoney_auth_token())
            except Exception:
                payload["cmoney_ok"] = False
            try:
                from biaoke_ingest import comment_api_status

                st = comment_api_status()
                payload["cmoney_comment_http"] = int(st.get("http") or 0)
            except Exception:
                payload["cmoney_comment_http"] = 0
            try:
                from config import get_db_path
                from data_hygiene import health_hygiene_summary

                payload["data_hygiene"] = _health_summary_cached(
                    "hygiene",
                    lambda: health_hygiene_summary(str(get_db_path() or "")),
                    str(get_db_path() or ""),
                )
            except sqlite3.OperationalError as exc:
                if _health_locked_error(exc):
                    self._serve_health_locked({**live, "db_locked": True})
                    return
                payload["data_hygiene"] = {
                    "dirty_pct_remaining": -1,
                    "fake_heuristic_remaining": -1,
                    "corrupt_files_count": -1,
                    "last_hygiene_ok": None,
                    "last_hygiene_at": None,
                }
            except Exception:
                payload["data_hygiene"] = {
                    "dirty_pct_remaining": -1,
                    "fake_heuristic_remaining": -1,
                    "corrupt_files_count": -1,
                    "last_hygiene_ok": None,
                    "last_hygiene_at": None,
                }
            payload["ok"] = bool(payload["serving"])
            payload["status"] = "healthy" if payload["serving"] else "unhealthy"
            _HEALTH_PAYLOAD_LAST_OK.clear()
            _HEALTH_PAYLOAD_LAST_OK.update(payload)
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(200 if payload["serving"] else 503)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except BrokenPipeError:
                pass
            return
        if route == "/ready":
            import json

            try:
                from config import get_db_path
                from ops_watchdog import watchdog_payload

                # 跟 /health 同一套便宜查詢。禁止 health_payload／run_automation_audit：
                # 正式站掃全庫會超過 45s，Threading 雖不擋 /live，但仍會拖死操作者。
                data = _cheap_health_data()
                watch = watchdog_payload(get_db_path())
                ready = bool(data.get("data_ok")) and not watch.get("missed")
                payload = {
                    "ready": ready,
                    "data_ok": bool(data.get("data_ok")),
                    "cap": data.get("cap") or "",
                    "latest_complete": data.get("latest_complete") or "",
                    "reasons": list(data.get("reasons") or []),
                    "watchdog": watch,
                    "jobs": watch.get("jobs") or {},
                }
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(200 if ready else 503)
            except Exception as e:
                body = json.dumps({"ready": False, "error": str(e)}, ensure_ascii=False).encode("utf-8")
                self.send_response(503)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if route.startswith("/k/"):
            import json as _json
            import re as _re
            from urllib.parse import parse_qs

            from config import get_db_path
            from kline_hop import fetch_yahoo_minutes, render_kline_html

            parts = [p for p in route.split("/") if p]
            sid = _re.sub(r"[^0-9A-Za-z]", "", (parts[1] if len(parts) > 1 else ""))[:8]
            interval = "D"
            span = None
            if "?" in self.path:
                qs = parse_qs(self.path.split("?", 1)[1])
                interval = (qs.get("i") or ["D"])[0]
                try:
                    span = int((qs.get("n") or ["0"])[0] or 0) or None
                except (TypeError, ValueError):
                    span = None
            if len(parts) >= 3 and parts[2] == "m":
                bars = fetch_yahoo_minutes(sid, interval or "15", get_db_path())
                body = _json.dumps({"bars": bars}, ensure_ascii=False).encode("utf-8")
                self.send_response(200 if sid else 404)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except BrokenPipeError:
                    pass
                return
            page = render_kline_html(
                sid, db_path=get_db_path(), interval=interval, live=True, span=span
            ).encode("utf-8")
            self.send_response(200 if sid else 404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            try:
                self.wfile.write(page)
            except BrokenPipeError:
                pass
            return
        if route in ("/inventory", "/db-status"):
            import json

            try:
                from config import get_db_path
                from import_health import inventory_payload

                payload = inventory_payload(get_db_path())
                payload["status"] = "inventory"
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
            except Exception as e:
                body = json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False).encode("utf-8")
                self.send_response(500)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if route in ("/automation-health", "/automation-audit"):
            import json

            try:
                from automation_health import run_automation_audit
                from config import fuse_end_date, get_db_path

                report = run_automation_audit(get_db_path(), cap=fuse_end_date())
                body = json.dumps(report, ensure_ascii=False).encode("utf-8")
                code = 200 if report.get("ok") else 503
                self.send_response(code)
            except Exception as e:
                body = json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False).encode("utf-8")
                self.send_response(500)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        # 奇兵選股介面／API（CONCEPT 38 看板）
        try:
            from config import get_db_path
            from theme_screener_http import handle_screener_get

            screener = handle_screener_get(route, self.path, get_db_path())
        except Exception as exc:
            screener = None
            if route.startswith("/api/screener") or route == "/screener":
                import json as _json

                body = _json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False).encode(
                    "utf-8"
                )
                self.send_response(500)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except BrokenPipeError:
                    pass
                return
        else:
            if screener is not None:
                code, body, ctype = screener
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except BrokenPipeError:
                    pass
                return

        self.send_response(404)
        self.end_headers()

    def _ops_authorized(self) -> bool:
        """fail-closed：環境沒設密鑰或標頭不符一律 401；通過前不准碰 DB。"""
        secret = (os.getenv("WAYNE_OPS_SECRET") or "").strip()
        got = (self.headers.get("X-Wayne-Ops-Secret") or "").strip()
        if secret and got == secret:
            return True
        self._json(401, {"ok": False, "error": "unauthorized"})
        return False

    def do_POST(self):
        """Ops 救援（需 X-Wayne-Ops-Secret）：
        - POST /ops/force-morning：常駐碟內立刻補寄今早海選兩支話筒
        - POST /ops/repair-market-db：缺 daily_quotes／壞庫時裝 Release＋救私人／飆大
        - POST /ops/disk-audit：只讀碟分項＋.corrupt-* 救援副本估量（不刪）
        - POST /ops/purge-rebuildable-disk：只刪確定可重建快取／過期教具
        - POST /ops/purge-corrupt-keep：只刪未列在 keep 的 .corrupt-*（正式庫永不刪）
        - POST /ops/biaoke-search：只讀正式庫 biaoke_posts（不准外抓 CMoney）
        - POST /ops/ai-desk-status：只讀白名單各人 AI 假錢倉（持倉／現金／近成交）
        - POST /ops/teach-trio-verify：preflight＋force 渲遠／近／超近（不搶 getUpdates）
        - POST /ops/theme-bootstrap：種子／精標 JSON＋38 CONCEPT（不搶 getUpdates）
        - POST /api/screener/override：覆寫個股概念標籤（寫庫，同一把密鑰）
        """
        import json

        route = self.path.split("?")[0]
        if route.startswith("/api/v2/"):
            from terminal_v2_api import handle_request

            handle_request(self, route)
            return
        if route == "/api/screener/override":
            if not self._ops_authorized():
                return
            try:
                from config import get_db_path
                from theme_screener_http import handle_screener_post

                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length > 0 else b"{}"
                out = handle_screener_post(route, raw, get_db_path())
            except Exception as exc:
                body = json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False).encode(
                    "utf-8"
                )
                self.send_response(500)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except BrokenPipeError:
                    pass
                return
            if out is None:
                self.send_response(404)
                self.end_headers()
                return
            code, body, ctype = out
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except BrokenPipeError:
                pass
            return
        if route not in (

            "/ops/force-morning",
            "/ops/repair-market-db",
            "/ops/disk-audit",
            "/ops/purge-rebuildable-disk",
            "/ops/purge-corrupt-keep",
            "/ops/biaoke-search",
            "/ops/ai-desk-status",
            "/ops/teach-trio-verify",
            "/ops/theme-bootstrap",
        ):
            self.send_response(404)
            self.end_headers()
            return
        if not self._ops_authorized():
            return
        # 讀 body（可空）；repair 可帶 {"force_release": true}
        raw_body = b""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length > 0:
            try:
                raw_body = self.rfile.read(min(length, 1_000_000))
            except Exception:
                raw_body = b""
        req_json: dict = {}
        if raw_body:
            try:
                parsed = json.loads(raw_body.decode("utf-8", errors="replace"))
                if isinstance(parsed, dict):
                    req_json = parsed
            except Exception:
                req_json = {}
        try:
            if route == "/ops/disk-audit":
                from disk_guard import (
                    audit_corrupt_copies,
                    inventory_data_disk,
                    load_corrupt_audit_result,
                    start_corrupt_audit_async,
                )
                from config import get_charts_dir, get_db_path

                dbp = get_db_path()
                root = os.path.dirname(dbp) or "."
                # result=1：讀背景結果；async=1：背景開跑立刻回；否則同步輕量探
                if req_json.get("result"):
                    corrupt = load_corrupt_audit_result(data_dir=root, db_path=dbp)
                    result = {
                        "ok": bool(corrupt.get("ok")),
                        "corrupt": corrupt,
                        "deleted": False,
                        "note": "讀已落檔結果；未刪。",
                    }
                    body = json.dumps(result, ensure_ascii=False).encode("utf-8")
                    self.send_response(200)
                elif req_json.get("async") or req_json.get("background"):
                    deep_limit = int(req_json.get("deep_limit") or 8)
                    max_seconds = float(req_json.get("max_seconds") or 240)
                    names = req_json.get("names")
                    if not isinstance(names, list):
                        names = None
                    started = start_corrupt_audit_async(
                        dbp,
                        data_dir=root,
                        deep_limit=deep_limit,
                        max_seconds=max_seconds,
                        names=names,
                    )
                    result = {
                        "ok": True,
                        "started": started,
                        "deleted": False,
                        "note": "背景完整度對質；稍後 result=1 取。最大檔≠最正確；未刪。",
                    }
                    body = json.dumps(result, ensure_ascii=False).encode("utf-8")
                    self.send_response(200)
                else:
                    want_inv = bool(req_json.get("inventory"))
                    deep_limit = int(req_json.get("deep_limit") or 8)
                    max_seconds = float(req_json.get("max_seconds") or 90)
                    names = req_json.get("names")
                    if not isinstance(names, list):
                        names = None
                    inv = None
                    if want_inv:
                        inv = inventory_data_disk(
                            root, charts_dir=get_charts_dir(), db_path=dbp, top_n=20
                        )
                    corrupt = audit_corrupt_copies(
                        dbp,
                        data_dir=root,
                        deep_limit=deep_limit,
                        max_seconds=max_seconds,
                        names=names,
                    )
                    result = {
                        "ok": True,
                        "inventory": (
                            {
                                "durable_mb": inv.get("durable_mb"),
                                "rebuildable_mb": inv.get("rebuildable_mb"),
                                "safe_delete_mb": inv.get("safe_delete_mb"),
                                "class_mb": inv.get("class_mb"),
                                "parts": inv.get("parts"),
                                "top": inv.get("top"),
                            }
                            if inv
                            else None
                        ),
                        "corrupt": corrupt,
                        "deleted": False,
                        "note": "只讀輕量完整度對質；最大檔≠最正確；未刪。要刪需另令。",
                    }
                    body = json.dumps(result, ensure_ascii=False).encode("utf-8")
                    self.send_response(200)
            elif route == "/ops/purge-rebuildable-disk":
                from disk_guard import purge_confirmed_rebuildable

                logger.info("ops /ops/purge-rebuildable-disk：只清可重建白名單＋過期教具")
                purged = purge_confirmed_rebuildable()
                result = {
                    "ok": True,
                    "deleted": True,
                    "kind": "rebuildable_only",
                    "result": purged,
                    "note": "未動 DB／.corrupt-*／aux／archive／近窗教具",
                }
                body = json.dumps(result, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
            elif route == "/ops/purge-corrupt-keep":
                from disk_guard import purge_corrupt_copies_keeping
                from config import get_db_path

                keep = req_json.get("keep") or []
                if not isinstance(keep, list):
                    keep = []
                confirm = bool(req_json.get("confirm"))
                logger.info(
                    "ops /ops/purge-corrupt-keep confirm=%s keep=%s",
                    confirm,
                    keep,
                )
                purged = purge_corrupt_copies_keeping(
                    get_db_path(),
                    keep_names=keep,
                    confirm=confirm,
                )
                result = {
                    "ok": bool(purged.get("ok")),
                    "deleted": bool(purged.get("deleted")),
                    "kind": "corrupt_keep",
                    "result": purged,
                    "note": "只刪未列 keep 的 .corrupt-*；正式庫永不刪。",
                }
                body = json.dumps(result, ensure_ascii=False).encode("utf-8")
                self.send_response(200 if purged.get("ok") else 400)
            elif route == "/ops/biaoke-search":
                # 只讀正式碟 biaoke_posts；給代理對最新回文，不准再外抓 CMoney。
                import sqlite3
                from config import get_db_path

                q = str(req_json.get("q") or req_json.get("query") or "").strip()
                since = str(req_json.get("since") or "").strip()[:10]
                limit = int(req_json.get("limit") or 30)
                limit = max(1, min(limit, 80))
                rows_out = []
                err = ""
                conn = None
                try:
                    if not q:
                        raise ValueError("empty q")
                    conn = sqlite3.connect(get_db_path(), timeout=30.0)
                    conn.execute("PRAGMA busy_timeout=30000")
                    conn.execute("PRAGMA journal_size_limit=67108864")
                    conn.row_factory = sqlite3.Row
                    # 原文含社團內容，不准出庫；只取長度供對質。
                    sql = (
                        "SELECT id, date, time, kind, layer, parent, "
                        "length(text) AS text_len FROM biaoke_posts "
                        "WHERE text LIKE ? "
                    )
                    args: list = [f"%{q}%"]
                    if since:
                        sql += " AND date >= ? "
                        args.append(since)
                    sql += " ORDER BY date DESC, time DESC LIMIT ?"
                    args.append(limit)
                    for r in conn.execute(sql, args):
                        rows_out.append(
                            {
                                "id": r["id"],
                                "date": r["date"],
                                "time": r["time"],
                                "kind": r["kind"],
                                "layer": r["layer"],
                                "parent": r["parent"],
                                "text": "[redacted]",
                                "redacted": True,
                                "text_len": int(r["text_len"] or 0),
                            }
                        )
                except Exception as exc:
                    err = str(exc)
                    logger.exception("ops /ops/biaoke-search 失敗")
                finally:
                    if conn is not None:
                        conn.close()
                result = {
                    "ok": not err,
                    "kind": "biaoke_search",
                    "q": q,
                    "since": since,
                    "n": len(rows_out),
                    "rows": rows_out,
                    "error": err,
                    "note": "只讀正式庫；不抓 CMoney；原文已遮蔽。",
                }
                body = json.dumps(result, ensure_ascii=False).encode("utf-8")
                self.send_response(200 if not err else 400)
            elif route == "/ops/ai-desk-status":
                # 2026-11-17 使用者鎖：模擬倉整包拿掉。端點保留免 404，回 retired。
                result = {
                    "ok": True,
                    "kind": "ai_desk_status",
                    "retired": True,
                    "n": 0,
                    "desks": [],
                    "error": "",
                    "note": "模擬倉已關閉；不下單、不建戶。",
                }
                body = json.dumps(result, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
            elif route == "/ops/teach-trio-verify":
                # 代理／本機驗收三窗：不碰 Telegram 輪詢；可 panels=trio|far|near|micro
                from config import get_db_path
                from biaoke_level_learn import ops_verify_teach_trio

                panels = str(req_json.get("panels") or "trio").strip().lower()
                logger.info("ops /ops/teach-trio-verify panels=%s", panels)
                result = ops_verify_teach_trio(get_db_path(), panels=panels)
                body = json.dumps(result, ensure_ascii=False).encode("utf-8")
                self.send_response(200 if result.get("ok") else 503)
            elif route == "/ops/theme-bootstrap":
                # 補種子／精標 JSON＋38 CONCEPT；不擋話筒、不搶 getUpdates
                import importlib.util
                from pathlib import Path as _P

                from config import get_db_path

                logger.info("ops /ops/theme-bootstrap")
                spec = importlib.util.spec_from_file_location(
                    "bootstrap_theme_for_screener",
                    _P(__file__).resolve().parent
                    / "scripts"
                    / "bootstrap_theme_for_screener.py",
                )
                mod = importlib.util.module_from_spec(spec)
                assert spec and spec.loader
                spec.loader.exec_module(mod)
                result = {"ok": True, **(mod.bootstrap(get_db_path()) or {})}
                body = json.dumps(result, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
            elif route == "/ops/repair-market-db":
                # 預設 force_release：過舊完整日／缺表都要換公開 Release
                force_release = True
                if "force_release" in req_json:
                    force_release = bool(req_json.get("force_release"))
                logger.info(
                    "ops /ops/repair-market-db：背景 ensure_market_db force_release=%s",
                    force_release,
                )

                def _repair_bg(force: bool = force_release) -> None:
                    try:
                        ensure_market_db(force_release=force)
                        from busy_window_notice import clear_busy_notices
                        from config import get_db_path
                        from db_recover import (
                            biaoke_post_count,
                            daily_quote_row_count,
                            market_quotes_fresh_ok,
                            private_row_total,
                        )
                        from import_health import latest_complete_quote_date

                        path = get_db_path()
                        clear_busy_notices(db_path=path)
                        logger.info(
                            "ops repair-market-db 結束 fresh_ok=%s quote_n=%s "
                            "latest=%s biaoke_n=%s private_n=%s",
                            market_quotes_fresh_ok(path),
                            daily_quote_row_count(path),
                            latest_complete_quote_date(path),
                            biaoke_post_count(path),
                            private_row_total(path),
                        )
                        # 清 health 快取，立刻露出 data_ok
                        _HEALTH_DATA_CACHE["at"] = 0.0
                        _HEALTH_DATA_CACHE["payload"] = None
                    except Exception:
                        logger.exception("ops /ops/repair-market-db 背景失敗")

                threading.Thread(
                    target=_repair_bg, name="ops-repair-market-db", daemon=True
                ).start()
                result = {
                    "ok": True,
                    "started": True,
                    "force_release": force_release,
                    "note": "ensure_market_db started on web service disk",
                }
                body = json.dumps(result, ensure_ascii=False).encode("utf-8")
                self.send_response(202)
            else:
                from main_runner import MainRunner

                logger.info("§14 /ops/force-morning：常駐碟背景 force_rescue_morning")
                # demote／補寄全交給 force_rescue_morning：新鮮 morning-claim 進行中不准
                # 先 demote 再開第二條（2026-10-27 整套雙寄根因）。
                # MainRunner() 可能很慢（Release／DB）；先 202 再背景建，不准拖死 ops POST。

                def _bg() -> None:
                    try:
                        result_bg = MainRunner().force_rescue_morning()
                        logger.info("§14 /ops/force-morning 背景補寄結束 %s", result_bg)
                    except Exception:
                        logger.exception("§14 /ops/force-morning 背景補寄失敗")

                threading.Thread(
                    target=_bg, name="ops-force-morning", daemon=True
                ).start()
                result = {
                    "ok": True,
                    "started": True,
                    "delivered": False,
                    "note": "force_rescue_morning started on web service disk",
                }
                body = json.dumps(result, ensure_ascii=False).encode("utf-8")
                self.send_response(202)
        except Exception as e:
            logger.exception("%s 失敗", route)
            body = json.dumps(
                {"ok": False, "error": str(e)}, ensure_ascii=False
            ).encode("utf-8")
            self.send_response(500)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except BrokenPipeError:
            pass

    def do_DELETE(self):
        route = self.path.split("?")[0]
        if route.startswith("/api/v2/"):
            from terminal_v2_api import handle_request

            handle_request(self, route)
            return
        self.send_response(404)
        self.end_headers()

    def log_message(self, format, *args):
        return


def start_health_server(port: int) -> threading.Thread:
    # 必須用 ThreadingHTTPServer：/automation-health、/inventory 會跑重查詢，
    # 單執行緒 HTTPServer 會把 Render 的 /live 健檢一起卡住 → 誤殺重啟 → 話筒全死。
    server = ThreadingHTTPServer(("0.0.0.0", port), HealthHandler)
    from terminal_v2_api import start_live_warmer
    start_live_warmer()

    def _run():
        logger.info("Health server 監聽 0.0.0.0:%s (/live /health /inventory)", port)
        server.serve_forever()

    t = threading.Thread(target=_run, name="health-http", daemon=True)
    t.start()
    return t


def _taipei_now() -> datetime:
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("Asia/Taipei"))
    except Exception:
        return datetime.now()


def catch_up_missed_jobs(now=None) -> None:
    """重啟補跑：已過死線的擁有排程（§14：未寄早報時海選→融合→尾盤→晚間）。"""
    from config import scheduler_may_push, scheduler_owns
    from main_runner import MainRunner

    now = now or _taipei_now()
    mins = now.hour * 60 + now.minute
    # 02:45 準點；補跑門檻同鐘，讓 03:00–04:00 DC 窗獨占（避撞）
    need_open_check = scheduler_owns("open_check") and mins >= (2 * 60 + 45)

    def _ensure_screen_cache(runner: MainRunner) -> None:
        """最新完整日若無 screen_sessions，補建快取（不寄），避免按海選全掃逾時。

        morning-claim 進行中不准搶掃：會跟 06:30 補寄互鎖 DB（§14 今早根因）。
        台北 06:30 前也不准背景全掃：會跟開機融合／飆大分析互鎖，
        /live 健檢 5s 逾時 → Render 殺行程 → 快取永遠建不完 → 重啟循環。
        """
        try:
            if runner.morning_claim_is_fresh_running():
                logger.info("補跑：早報 morning-claim 進行中，略過背景補建海選快取")
                return
            # 用 catch_up 的 now（台北）；06:30 早報路徑會建快取。
            if mins < (6 * 60 + 30):
                logger.info(
                    "補跑：台北 06:30 前略過背景補建海選快取（避 Render 健檢重啟循環）"
                )
                return
            from import_health import latest_complete_quote_date
            from screen_sessions import screen_session_has_data
            from screening_engine import build_and_cache_full_screening

            as_of = latest_complete_quote_date(runner.db_path)
            if as_of and not screen_session_has_data(runner.db_path, as_of):
                logger.info("補跑：基準日 %s 無海選快取，背景補建（不寄）", as_of)
                build_and_cache_full_screening(runner.db_path)
        except Exception:
            logger.exception("補跑海選快取失敗（不擋）")

    # D.C 情境預估日對質：最高指令只准台北 03:00–04:00（含週末）。
    # 準點 03:00 排程；晚上／白天／deploy catch-up 不准再拉整輪渲圖。
    need_dc_sf = (
        scheduler_owns("dc_sf_silent")
        and (3 * 60) <= mins < (4 * 60)
    )
    if now.weekday() >= 5:
        # 週末仍補深夜開盤查核（查週一／週日），其他盤中排程略過。
        # 另：若最新基準日 screen_sessions 空，補建快取（不寄），避免週末按海選全掃逾時。
        runner = None
        if need_open_check:
            runner = MainRunner()
            logger.info("補跑：已過台灣 02:45，若深夜開盤查核沒落檔就補跑")
            try:
                runner.run_nightly_open_check(now=now)
            except Exception:
                logger.exception("補跑深夜開盤查核失敗（不擋）")
        if need_dc_sf:
            try:
                from dc_scenario_silent_verify import night_tick as dc_sf_night_tick

                logger.info("補跑：台北 03:00–04:00 窗內，D.C 情境預估日對質（不擋飆大）")
                dc_sf_night_tick(skip_if_done=True, now=now)
            except Exception:
                logger.exception("補跑 dc_sf_silent 失敗（不擋）")
        runner = runner or MainRunner()
        _ensure_screen_cache(runner)
        return
    need_fuse = scheduler_owns("fuse") and mins >= 16 * 60 + 30
    need_morning = scheduler_owns("morning") and mins >= 6 * 60 + 30
    # 台北 06:45：復原路漏斗早盤版（開市日；不寄）
    need_recovery = scheduler_owns("recovery") and mins >= (6 * 60 + 45)
    # 台北 14:30：黃培碩對讀飆大畫線（開市日；非買訊）
    need_huang = scheduler_owns("huang_teach") and mins >= (14 * 60 + 30)
    # 雙時段比價（原 12:45 midday）已永久停用：不准補跑、不准再寄。
    need_evening = scheduler_owns("evening") and mins >= 20 * 60
    # 準點／過 21:00：補寄。另：盤後基準日名單不是現行藍▲掃（card_lz_paint）
    # → 重開立刻補掃並推，不必空等 21:00（錯推更正／部署後重推）。
    need_winrate = scheduler_owns("winrate") and mins >= 21 * 60
    winrate_stale = False
    if scheduler_owns("winrate") and not need_winrate:
        try:
            from config import get_db_path
            from import_health import latest_complete_quote_date
            from winrate_buypoint import roster_is_current

            _as_of = latest_complete_quote_date(get_db_path())
            if _as_of and not roster_is_current(get_db_path(), _as_of):
                need_winrate = True
                winrate_stale = True
        except Exception:
            logger.debug("勝率買點名單是否現行略過", exc_info=True)
    runner = MainRunner()
    if need_dc_sf:
        try:
            from dc_scenario_silent_verify import night_tick as dc_sf_night_tick

            logger.info("補跑：台北 03:00–04:00 窗內，D.C 情境預估日對質（不擋飆大）")
            dc_sf_night_tick(skip_if_done=True, now=now)
        except Exception:
            logger.exception("補跑 dc_sf_silent 失敗（不擋）")
    if not any(
        (
            need_fuse,
            need_morning,
            need_recovery,
            need_evening,
            need_winrate,
            need_open_check,
            need_huang,
        )
    ):
        # 平日重開也要確保最新完整日有海選快取（例如 pipeline success 但 sessions 被清掉）。
        _ensure_screen_cache(runner)
        return
    if need_recovery and not need_morning:
        # 早報仍欠寄時先讓 morning；已過 06:45 且早報好了才補復原桌
        try:
            from recovery_funnel import run_recovery_job

            logger.info("補跑：已過台灣 06:45，復原路漏斗早盤版")
            run_recovery_job(runner.db_path, skip_if_done=True, tag="morning0645")
        except Exception:
            logger.exception("補跑 recovery 失敗（不擋）")
    if need_huang:
        try:
            from tw_holidays import closed_tw_session

            closed_huang = closed_tw_session(now=now, db_path=runner.db_path)
        except Exception:
            closed_huang = None
        if closed_huang is not None:
            logger.info(
                "補跑：今日台股休市 %s，跳過黃培碩對讀畫線",
                closed_huang.get("ymd"),
            )
        else:
            logger.info("補跑：已過台灣 14:30，若黃培碩對讀畫線沒成功就補跑")
            try:
                from huang_teach_sync import run_huang_teach_sync

                run_huang_teach_sync(runner.db_path, skip_if_done=True, now=now)
            except Exception:
                logger.exception("補跑 huang_teach 失敗（不擋）")
    if need_open_check:
        logger.info("補跑：已過台灣 02:45，若深夜開盤查核沒落檔就補跑")
        try:
            runner.run_nightly_open_check(now=now)
        except Exception:
            logger.exception("補跑深夜開盤查核失敗（不擋）")
    # §14：未寄早報時先寄再融合。fuse 先跑會鎖死 DB，force-morning／補寄永遠到不了寄出。
    if need_morning:
        # 基準日當日（剛融合完）不提早寄：要等隔天 06:30 吃美股隔夜。
        try:
            from import_health import latest_complete_quote_date

            as_of = latest_complete_quote_date(runner.db_path)
        except Exception:
            as_of = None
        today = now.strftime("%Y%m%d")
        if as_of and today <= str(as_of):
            logger.info(
                "補跑：基準日 %s 當日不提早寄早上海選（等隔日 06:30 吃美股）",
                as_of,
            )
        else:
            # 已寄出回執先補標，再開 demote／補寄（防蓋戳失敗後雙寄）
            try:
                n_rec = runner.reconcile_push_deliveries(prefix="screen-")
                if n_rec:
                    logger.info("補跑依寄出回執補標 success %s 筆", n_rec)
            except Exception:
                logger.exception("補跑 reconcile 寄出回執失敗（不擋）")
            # 開機 demote 若曾 DB lock 失敗，每輪補跑再清一次 pre-boot orphan（§14）。
            try:
                n_inc = runner.demote_orphaned_increment_claims()
                if n_inc:
                    logger.info(
                        "補跑清掉 orphan increment-claim %s 筆，讓路早報",
                        n_inc,
                    )
            except Exception:
                logger.exception("補跑清 orphan increment-claim 失敗（不擋）")
            try:
                n_orphan = runner.demote_orphaned_morning_claims()
                if n_orphan:
                    logger.info(
                        "補跑清掉 orphan morning-claim %s 筆，改為可補寄",
                        n_orphan,
                    )
            except Exception:
                logger.exception("補跑清 orphan morning-claim 失敗（不擋）")
            logger.info("補跑：已過台灣 06:30，若今早海選沒寄過就補寄（先於盤後融合）")
            runner.run_morning_screen(skip_if_done=True)
    if need_fuse:
        # 休市日（光復節補假／颱風停班／連假）：早報已認無開盤 → 不准 fuse 補跑
        # 必須吃 catch-up 的 now（台北），不准另用機器「今天」誤判開市日測試。
        try:
            from tw_holidays import closed_tw_session

            closed_fuse = closed_tw_session(now=now, db_path=runner.db_path)
        except Exception:
            closed_fuse = None
        if closed_fuse is not None:
            logger.info(
                "補跑：今日台股休市 %s %s，跳過盤後融合補跑（開市日才融合）",
                closed_fuse.get("ymd"),
                closed_fuse.get("zh"),
            )
        else:
            logger.info("補跑：已過台灣 16:30，若盤後融合沒成功就補跑")
            try:
                n_inc = runner.demote_orphaned_increment_claims()
                if n_inc:
                    logger.info("補跑清掉 orphan increment-claim %s 筆，改為可融合", n_inc)
            except Exception:
                logger.exception("補跑清 orphan increment-claim 失敗（不擋）")
            try:
                n_fake = runner.demote_premature_increment_success(now=now)
                if n_fake:
                    logger.info(
                        "補跑降假盤後融合 success %s 筆（跨午夜誤標），改為可真融",
                        n_fake,
                    )
            except Exception:
                logger.exception("補跑降假盤後融合 success 失敗（不擋）")
            runner.run_increment_job(
                skip_if_done=True, notify=scheduler_may_push("fuse")
            )
    if need_evening:
        logger.info("補跑：已過台灣 20:00，晚間快照若已寫過仍再跑 AI 模擬倉")
        runner.run_evening_screen(skip_if_done=True, notify=False)
    if need_winrate:
        try:
            runner.reconcile_push_deliveries(prefix="winrate-bp-")
        except Exception:
            logger.exception("補跑 winrate reconcile 失敗（不擋）")
        from config import winrate_evening_notify_enabled

        # 話筒臉改 06:30 勝率＋大量圖；21:00 預設只落檔／AI（WAYNE_WINRATE_NOTIFY=1 才寄）
        wr_notify = scheduler_may_push("winrate") and winrate_evening_notify_enabled()
        try:
            from datetime import datetime
            from zoneinfo import ZoneInfo

            if datetime.now(ZoneInfo("Asia/Taipei")).strftime("%Y%m%d") == "20261002":
                wr_notify = False
                logger.info("補跑：2026-10-02 使用者鎖今晚不推勝率買點→只重掃")
        except Exception:
            logger.debug("勝率買點當晚不推判斷略過", exc_info=True)
        # 當日若已寄過（pipeline success 或寄出回執）但掃版鍵失效→只重掃不重寄
        try:
            from import_health import latest_complete_quote_date
            from winrate_buypoint import pipeline_run_key, roster_is_current

            _as_of = latest_complete_quote_date(runner.db_path)
            _key = pipeline_run_key(_as_of or "none")
            if (
                wr_notify
                and _as_of
                and runner.push_already_delivered(_key)
                and not roster_is_current(runner.db_path, _as_of)
            ):
                wr_notify = False
                logger.info("補跑：勝率買點當日已寄過、名單非現行→重掃不重寄")
        except Exception:
            logger.debug("勝率買點是否已寄判斷略過", exc_info=True)
        if winrate_stale:
            logger.info(
                "補跑：勝率買點名單非現行藍▲掃，立刻重掃%s",
                "並補寄" if wr_notify else "（不寄）",
            )
        else:
            logger.info(
                "補跑：已過台灣 21:00，勝率買點落檔／AI%s",
                "並補寄" if wr_notify else "（話筒不寄；早報才寄）",
            )
        runner.run_winrate_buypoint(skip_if_done=True, notify=wr_notify)
    # 平日補跑之後仍確認快取在；success 但 sessions 空會被 morning 路徑補，這裡再兜一次。
    _ensure_screen_cache(runner)


_RETRYABLE_WATCHDOG = {
    "increment": "fuse",
    "morning_screen": "morning",
}


def retry_missed_owned_jobs(now=None) -> list:
    """死人開關先補跑本行程擁有的融合／海選，再決定要不要告警。不重試 Release zip。"""
    from config import get_db_path, scheduler_may_push, scheduler_owns
    from main_runner import MainRunner
    from ops_watchdog import missed_jobs

    missed = missed_jobs(get_db_path(), now=now)
    kinds = {m["kind"] for m in missed}
    ran: list = []
    runner = None
    # 先融合再海選，名單才吃得到剛補上的收盤。（雙時段比價已停用）
    for kind in ("increment", "morning_screen"):
        if kind not in kinds:
            continue
        job = _RETRYABLE_WATCHDOG[kind]
        if not scheduler_owns(job):
            continue
        runner = runner or MainRunner()
        logger.info("死人開關補跑 %s", kind)
        if kind == "morning_screen":
            runner.run_morning_screen(skip_if_done=True)
        else:
            now = now or _taipei_now()
            mins = now.hour * 60 + now.minute
            # 與開機融合同一道閘：06:30 前半夜補 fuse 會把 /live 拖死重啟。
            if mins < (6 * 60 + 30):
                logger.info("死人開關：台北 06:30 前不補跑 fuse（避健檢重啟循環）")
                continue
            try:
                n_fake = runner.demote_premature_increment_success(now=now)
                if n_fake:
                    logger.info(
                        "死人開關降假盤後融合 success %s 筆，改為可真融", n_fake
                    )
            except Exception:
                logger.exception("死人開關降假盤後融合 success 失敗（不擋）")
            runner.run_increment_job(skip_if_done=True, notify=scheduler_may_push("fuse"))
        ran.append(kind)
    return ran


def _seconds_until(hour: int, minute: int) -> float:
    now = _taipei_now()
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if now >= target:
        target = target + timedelta(days=1)
    return max(5.0, (target - now).total_seconds())


def run_scheduled_job(kind: str) -> None:
    """依排程擁有者分派：不屬於本行程的排程直接跳過，不是屬於的也不亂推播。

    同一個工作被 GHA 與 Render 各跑一次時，兩邊的 pipeline_runs 互相看不到，
    skip_if_done 失效，使用者就會收到兩份一樣的推播。
    """
    from config import (
        scheduler_may_push,
        scheduler_owns,
        winrate_evening_notify_enabled,
    )
    from main_runner import MainRunner

    if not scheduler_owns(kind):
        logger.info("排程 %s 非本行程擁有（role=%s），略過", kind, _scheduler_role())
        return

    push = scheduler_may_push(kind)
    runner = MainRunner()
    if kind == "dc_sf_silent":
        # 與飆大互不影響：專鍵／專鎖／不呼叫 ingest／absorb；失敗不擋其他排程
        try:
            from dc_scenario_silent_verify import night_tick as dc_sf_night_tick

            dc_sf_night_tick(skip_if_done=True)
        except Exception:
            logger.exception("排程 dc_sf_silent 失敗（不擋飆大／查股）")
        return
    if kind == "morning":
        runner.run_morning_screen(skip_if_done=True, notify=push)
    elif kind == "midday":
        # 雙時段比價已永久停用；舊呼叫／殘鍵一律略過，不准再寄。
        logger.info("排程 midday 已停用，略過")
        return
    elif kind == "evening":
        runner.run_evening_screen(skip_if_done=True, notify=False)
    elif kind == "winrate":
        # 話筒改 06:30 早報；21:00 預設只落檔＋AI（WAYNE_WINRATE_NOTIFY=1 才寄）
        wr_push = bool(push) and winrate_evening_notify_enabled()
        runner.run_winrate_buypoint(skip_if_done=True, notify=wr_push)
    elif kind == "typhoon":
        runner.run_typhoon_peek()
    elif kind == "open_check":
        try:
            runner.run_nightly_open_check()
        except Exception:
            logger.exception("排程 open_check 失敗（不擋）")
    elif kind == "huang_teach":
        # 台北 14:30：黃培碩當日片（若有）對讀飆大→教導三窗畫線；非買訊、不寄話筒
        try:
            from huang_teach_sync import run_huang_teach_sync

            run_huang_teach_sync(runner.db_path, skip_if_done=True)
        except Exception:
            logger.exception("排程 huang_teach 失敗（不擋）")
        return
    elif kind == "recovery":
        # 台北 06:45：復原路漏斗早盤版（吃昨收 desk；不寄話筒）
        try:
            from recovery_funnel import run_recovery_job

            run_recovery_job(runner.db_path, skip_if_done=True, tag="morning0645")
        except Exception:
            logger.exception("排程 recovery 失敗（不擋）")
        return
    else:
        runner.run_increment_job(skip_if_done=True, notify=push)
    if kind in ("morning", "fuse", "evening", "winrate", "typhoon", "open_check"):
        try:
            from biaoke_ingest import run_biaoke_ingest_quiet

            run_biaoke_ingest_quiet()
        except Exception:
            logger.exception("飆大公開文匯入略過")
        if kind == "fuse":
            try:
                from biaoke_facts import refresh_after_market_fuse

                refresh_after_market_fuse(runner.db_path, kind=kind)
            except Exception:
                logger.exception("飆大對回主庫略過")
            try:
                runner._refresh_screener_market_fields(label="fuse-sched")
            except Exception:
                logger.exception("選股收盤／市值刷新略過")


def _scheduler_role() -> str:
    from config import scheduler_role

    return scheduler_role()


def start_daily_scheduler():
    role = _scheduler_role()
    if role == "off":
        logger.info("WAYNE_SCHEDULER_ROLE=off：本行程不跑任何排程")
        return None
    logger.info(
        "排程角色 %s（data＝常駐寄 06:30 海選；雙時段比價已停用；GHA 只算名單不寄）",
        role,
    )

    def _next_slot():
        from datetime import timedelta

        now = _taipei_now()
        # open_check＝02:45（輕）；dc_sf_silent＝03:00（03:00–04:00 窗；與飆大 01:00 錯開）
        # 盤後飆大彙整＝融合成功後 postfuse＋隔日 01:00（見 biaoke_absorb；已拿掉 17:40／18:50／22:30）
        # 雙時段比價（原 12:45 midday）已永久刪除，不准再排。
        slots = (
            (2, 45, "open_check"),
            (3, 0, "dc_sf_silent"),
            (6, 30, "morning"),
            (6, 45, "recovery"),  # 復原路漏斗早盤版（吃昨收 desk）
            (14, 30, "huang_teach"),  # 黃培碩當日片對讀飆大→教導畫線（開市日）
            (16, 30, "fuse"),
            (20, 0, "evening"),
            (21, 0, "winrate"),
            (5, 10, "typhoon"),
            (22, 15, "typhoon"),
        )
        best = None
        for day_off in range(0, 8):
            day = now + timedelta(days=day_off)
            for hour, minute, kind in slots:
                if kind in ("open_check", "dc_sf_silent"):
                    # 每天都跑（含週末）：開盤查核／D.C 情境預估日對質（30 日曆日窗內另判）
                    pass
                elif kind == "typhoon":
                    if day.weekday() == 5:
                        continue
                elif day.weekday() >= 5:
                    continue
                t = day.replace(hour=hour, minute=minute, second=0, microsecond=0)
                if t <= now:
                    continue
                wait = (t - now).total_seconds()
                if best is None or wait < best[0]:
                    best = (max(5.0, wait), kind, t)
        return best

    def _loop():
        # 長睡若被前一檔拖過 06:30，下一檔要到 16:30 才醒，開市日早報會漏。
        # 每輪先補跑、睡眠切片，漏了就在下一分鐘內補寄（§14）。
        _slice_s = 60.0
        # §14：orphan morning／increment claim 必須開機立刻降，不准空等 180s 聽筒窗才清。
        try:
            from main_runner import MainRunner

            _boot_runner = MainRunner()
            n_inc = _boot_runner.demote_orphaned_increment_claims()
            if n_inc:
                logger.info(
                    "開機立刻清掉 orphan increment-claim %s 筆，讓路早報",
                    n_inc,
                )
            n_orphan = _boot_runner.demote_orphaned_morning_claims()
            if n_orphan:
                logger.info(
                    "開機立刻清掉 orphan morning-claim %s 筆，改為可補寄",
                    n_orphan,
                )
        except Exception:
            logger.exception("開機立刻清 orphan claim 失敗（不擋）")
        # 開機先讓 /live＋聽筒站穩；立刻 catch_up 拉海選／情境渲圖會跟第一檔查股搶 2GB→502。
        _boot_catchup_delay_s = 180.0
        logger.info("排程：延後 %.0f 秒再補跑，先開聽筒", _boot_catchup_delay_s)
        time.sleep(_boot_catchup_delay_s)
        # §14：延遲窗內若又寫入逾齡／pre-boot claim，補跑前再清一次。
        try:
            from main_runner import MainRunner

            _r2 = MainRunner()
            n_inc = _r2.demote_orphaned_increment_claims()
            if n_inc:
                logger.info("開機清掉 orphan increment-claim %s 筆，讓路早報", n_inc)
            n_orphan = _r2.demote_orphaned_morning_claims()
            if n_orphan:
                logger.info(
                    "開機清掉 orphan morning-claim %s 筆，改為可補寄",
                    n_orphan,
                )
        except Exception:
            logger.exception("開機清 orphan claim 失敗（不擋補跑）")
        while True:
            try:
                catch_up_missed_jobs()
            except Exception:
                logger.exception("補跑錯過的排程失敗")

            nxt = _next_slot()
            if not nxt:
                time.sleep(_slice_s)
                continue
            wait, kind, when = nxt
            if wait > _slice_s + 5.0:
                logger.info(
                    "排程：約 %.0f 秒後台灣 %s %s（每 %.0f 秒核對補跑）",
                    wait,
                    when.strftime("%m/%d %H:%M"),
                    kind,
                    _slice_s,
                )
                time.sleep(_slice_s)
                continue
            logger.info("排程：約 %.0f 秒後台灣 %s %s", wait, when.strftime("%m/%d %H:%M"), kind)
            time.sleep(wait)
            try:
                now = _taipei_now()
                if kind in ("open_check", "dc_sf_silent"):
                    # dc_sf_silent 含週末；與飆大隔離，失敗不擋其他排程
                    pass
                elif kind == "typhoon":
                    if now.weekday() == 5:
                        continue
                elif now.weekday() >= 5:
                    continue
                run_scheduled_job(kind)
            except Exception as e:
                logger.error("排程 %s 失敗: %s", kind, e, exc_info=True)

    t = threading.Thread(target=_loop, name="daily-scheduler", daemon=True)
    t.start()
    return t


def start_watchdog():
    """死人開關：排程過了死線還沒 success 就推 Telegram（同一天同一排程只推一次）。"""
    from ops_watchdog import watchdog_enabled

    if not watchdog_enabled():
        logger.info("WAYNE_WATCHDOG_ENABLED=false：不啟動排程死人開關")
        return None

    interval = 900

    def _loop():
        # 開機先讓冷啟動抓庫跑完，否則會把「還在下載」誤報成排程沒跑。
        time.sleep(max(_boot_grace_seconds(), 120))
        from config import get_db_path
        from ops_watchdog import format_watchdog_alert, watchdog_scan

        while True:
            try:
                # 先把已寄回執補蓋 pipeline success，再補跑／告警；
                # 避免「話筒已收到、pipeline 無紀錄」再嚇一則排程未完成。
                try:
                    from main_runner import MainRunner

                    _wd = MainRunner()
                    _wd.reconcile_push_deliveries(prefix="screen-")
                except Exception:
                    logger.exception("死人開關 reconcile 失敗")
                try:
                    retry_missed_owned_jobs()
                except Exception:
                    logger.exception("死人開關補跑失敗")
                scan = watchdog_scan(get_db_path())
                alerts = scan.get("alerts") or []
                if alerts:
                    text = format_watchdog_alert(alerts)
                    logger.warning("死人開關觸發：%s", [a.get("run_date") for a in alerts])
                    try:
                        from main_runner import MainRunner

                        # Q17：故障／排程告警兩人同一套（對齊早報雙人）
                        MainRunner()._broadcast_family(text)
                    except Exception:
                        logger.exception("死人開關推播失敗")
            except Exception:
                logger.exception("死人開關掃描失敗")
            time.sleep(interval)

    t = threading.Thread(target=_loop, name="ops-watchdog", daemon=True)
    t.start()
    return t


def _morning_digest_still_due() -> bool:
    """已過 06:30 且早報尚未 success → 開機融合必須讓路（§14）。

    開市日＝screen-{as_of}；休市日＝us-digest-{ymd}（精簡美股早報，仍輕量讓路）。
    """
    try:
        from tw_holidays import closed_tw_session
        from import_health import latest_complete_quote_date
        from main_runner import MainRunner
        from config import get_db_path

        now = _taipei_now()
        if now.weekday() >= 5:
            return False
        if (now.hour * 60 + now.minute) < (6 * 60 + 30):
            return False
        db = get_db_path()
        closed = closed_tw_session(db_path=db)
        runner = MainRunner()
        if closed is not None:
            ymd = str(closed.get("ymd") or now.strftime("%Y%m%d")).strip()
            return runner.pipeline_status(f"us-digest-{ymd}") != "success"
        as_of = latest_complete_quote_date(db)
        if not as_of:
            return True
        st = runner.pipeline_status(f"screen-{as_of}")
        return st != "success"
    except Exception:
        logger.debug("早報是否仍欠寄判斷略過", exc_info=True)
        return False


def start_market_backfill(delay_s: float = 0):
    """Deploy 後 Release zip 可能缺最近交易日；背景 UPSERT 進現有 wayne_market.db。

    開市日早報未寄前不准搶開機融合（DB lock／OOM 會卡死 morning-claim，§14）。
    """

    def _run():
        try:
            if delay_s > 0:
                logger.info("延後 %.0f 秒再啟動盤後融合（Render 省記憶體）", delay_s)
                time.sleep(delay_s)
            # 最多再等 20 分讓 catch-up 早報先寄；仍未寄才融合（不准永遠擋補庫）。
            waited = 0.0
            while _morning_digest_still_due() and waited < 1200.0:
                if waited == 0.0:
                    logger.info(
                        "開市日早報尚未寄達，開機融合讓路（§14）；最多再等 20 分"
                    )
                time.sleep(30.0)
                waited += 30.0
            if waited > 0.0 and _morning_digest_still_due():
                logger.warning(
                    "早報仍未 success，逾時後仍啟動開機融合（不永久擋）"
                )
            from main_runner import MainRunner
            from tw_holidays import closed_tw_session

            runner_bf = MainRunner()
            closed_bf = closed_tw_session(db_path=runner_bf.db_path)
            if closed_bf is not None:
                logger.info(
                    "啟動後融合略過：今日台股休市 %s %s（開市日才融合）",
                    closed_bf.get("ymd"),
                    closed_bf.get("zh"),
                )
                return
            # 台北 06:30 前開機融合會跟補跑海選／飆大分析互鎖 SQLite，
            # 連 /live 都回不來 → Render 5s 健檢殺行程形成重啟循環。
            # 06:30 後／16:30 準點再補；深夜只開聽筒。
            now_bf = _taipei_now()
            mins_bf = now_bf.hour * 60 + now_bf.minute
            if mins_bf < (6 * 60 + 30):
                logger.info(
                    "啟動後融合略過：台北 06:30 前（避 Render 健檢重啟循環）"
                )
                return
            logger.info("啟動後融合官方日K／法人／財報（不推播）")
            n = runner_bf.run_increment_job(skip_if_done=True, notify=False)
            logger.info("啟動後融合完成（當日檔數／回補 %s）", n)
        except Exception:
            logger.exception("啟動後融合失敗")

    t = threading.Thread(target=_run, name="market-fuse", daemon=True)
    t.start()
    return t


def _record_biaoke_seed_status(result: dict) -> None:
    from datetime import datetime
    from zoneinfo import ZoneInfo

    _BIAOKE_SEED_STATUS["biaoke_seed_ok"] = bool(result.get("ok"))
    _BIAOKE_SEED_STATUS["biaoke_seed_n"] = int(result.get("biaoke_n") or 0)
    _BIAOKE_SEED_STATUS["biaoke_seed_source"] = str(result.get("source") or "")
    _BIAOKE_SEED_STATUS["biaoke_seed_error"] = str(result.get("error") or "")
    _BIAOKE_SEED_STATUS["biaoke_seed_steps"] = list(result.get("steps") or [])
    _BIAOKE_SEED_STATUS["biaoke_seed_at"] = datetime.now(
        ZoneInfo("Asia/Taipei")
    ).strftime("%Y-%m-%d %H:%M:%S")
    _BIAOKE_SEED_STATUS["private_n"] = int(result.get("private_n") or 0)
    merged = result.get("private_merged") or {}
    _BIAOKE_SEED_STATUS["private_merged_tables"] = int(len(merged))
    if "biaoke_ingest_ok" in result:
        _BIAOKE_SEED_STATUS["biaoke_ingest_ok"] = result.get("biaoke_ingest_ok")
        _BIAOKE_SEED_STATUS["biaoke_ingest_error"] = str(
            result.get("biaoke_ingest_error") or ""
        )
    # 清 health 快取，立刻露出新 biaoke_n
    _HEALTH_DATA_CACHE["at"] = 0.0
    _HEALTH_DATA_CACHE["payload"] = None


def force_seed_biaoke_baseline() -> dict:
    """開機強制：corrupt 優先 → seed archive_1709；狀態寫入 /health。"""
    from config import get_db_path
    from db_recover import force_biaoke_baseline

    path = get_db_path()
    try:
        result = force_biaoke_baseline(path)
    except Exception as exc:
        logger.exception("force_biaoke_baseline 炸了")
        result = {
            "ok": False,
            "biaoke_n": 0,
            "source": "",
            "error": f"force_exception:{exc}",
            "steps": [],
        }
    _record_biaoke_seed_status(result)
    if result.get("ok"):
        logger.info(
            "飆大底圖就緒 source=%s biaoke_n=%s private_n=%s steps=%s",
            result.get("source"),
            result.get("biaoke_n"),
            result.get("private_n"),
            result.get("steps"),
        )
        # archive 只到舊窗；10/3 晚間主文／自回要立刻抓，不准等 poller 90 秒
        try:
            from biaoke_ingest import ingest_public_posts

            ing = ingest_public_posts(db_path=path, max_ids=12, refresh_latest=3)
            ok_ing = bool(ing.get("ok", True))
            result["biaoke_ingest_ok"] = ok_ing
            result["biaoke_ingest_error"] = str(ing.get("reason") or "")
            from db_recover import biaoke_post_count

            result["biaoke_n"] = biaoke_post_count(path)
            _record_biaoke_seed_status(result)
            logger.info(
                "開機立刻抓文 overlay fetched=%s added=%s replies=%s ok=%s",
                ing.get("fetched"),
                ing.get("added"),
                ing.get("replies"),
                ok_ing,
            )
        except Exception as exc:
            logger.exception("開機立刻抓文失敗")
            result["biaoke_ingest_ok"] = False
            result["biaoke_ingest_error"] = f"ingest_exception:{exc}"
            _record_biaoke_seed_status(result)
    else:
        logger.error(
            "飆大底圖未就緒 error=%s biaoke_n=%s steps=%s",
            result.get("error"),
            result.get("biaoke_n"),
            result.get("steps"),
        )
    return result


def ensure_market_db(*, force_release: bool = False) -> None:
    """確保行情庫可讀：清錯位 wal/shm → 優先救 .corrupt-*（biaoke≥1700）→ 再 Release。

    不准只搬 .db 留下 -wal／-shm（會讓新庫套舊 WAL 永遠 quick_check 紅）。
    不准留下 health 長期 db_ok=false／biaoke 空／完整日過舊卻不再重試。
    force_release：ops 急救直接換公開 Release（仍 salvage 私人／飆大）。
    """
    from config import get_db_path
    from db_recover import ensure_market_db_recoverable

    path = get_db_path()
    try:
        result = ensure_market_db_recoverable(path, force_release=force_release)
    except Exception:
        logger.exception("行情庫復原失敗")
        force_seed_biaoke_baseline()
        return
    if result.get("ok"):
        try:
            size_mb = os.path.getsize(path) / 1e6
        except OSError:
            size_mb = 0
        logger.info(
            "行情庫就緒 source=%s biaoke_n=%s quote_n=%s（%.0f MB）actions=%s",
            result.get("source"),
            result.get("biaoke_n"),
            result.get("quote_n"),
            size_mb,
            result.get("actions"),
        )
        # 飆大已夠也要再跑 force（裡面會 ATTACH 救私人）；空 overlay 則 seed＋ingest
        force_seed_biaoke_baseline()
        # 行情庫復原可能整檔換庫，蓋掉選股快照股本 → 復原後立刻重掛 theme bootstrap
        try:
            import importlib.util
            from pathlib import Path as _P

            spec = importlib.util.spec_from_file_location(
                "bootstrap_theme_for_screener",
                _P(__file__).resolve().parent / "scripts" / "bootstrap_theme_for_screener.py",
            )
            mod = importlib.util.module_from_spec(spec)
            assert spec and spec.loader
            spec.loader.exec_module(mod)
            stats = mod.bootstrap(path)
            logger.info(
                "theme bootstrap after market-db stocks=%s cap=%s",
                (stats.get("coverage_after") or {}).get("stocks"),
                (stats.get("coverage_after") or {}).get("with_capital"),
            )
        except Exception:
            logger.exception("行情庫就緒後 theme bootstrap 失敗（不擋開機）")
        return
    logger.error(
        "行情庫仍無法讀取 path=%s actions=%s（將由背景重試）",
        path,
        result.get("actions"),
    )
    _record_biaoke_seed_status(
        {
            "ok": False,
            "biaoke_n": 0,
            "source": "",
            "error": "db_unreadable",
            "steps": list(result.get("actions") or []),
        }
    )


def _biaoke_ready(db_path: str, *, min_n: int = 1700) -> bool:
    try:
        from db_recover import biaoke_post_count
        from import_health import db_quick_check_ok

        if not db_quick_check_ok(db_path, min_bytes=1):
            return False
        return int(biaoke_post_count(db_path) or 0) >= int(min_n)
    except Exception:
        return False


def _market_db_ready(db_path: str, *, min_n: int = 1700) -> bool:
    """復原重試停手閘：可讀＋官方日 K 新鮮（完整日≥fuse_end）＋飆大底圖夠。"""
    try:
        from db_recover import market_quotes_fresh_ok

        if not _biaoke_ready(db_path, min_n=min_n):
            return False
        return bool(market_quotes_fresh_ok(db_path))
    except Exception:
        return False


def start_market_db_recovery_loop() -> threading.Thread:
    """db 不可讀、缺日 K、或 biaoke 空就重試 ensure_market_db（含 Release＋corrupt 救回）。

    不准開機失敗後永遠停在 unread／空 overlay／無 daily_quotes 空殼。
    """

    def _loop():
        from config import get_db_path

        delays = (5, 15, 30, 60, 120, 180, 300)
        idx = 0
        while True:
            path = get_db_path()
            if _market_db_ready(path):
                logger.info("行情庫＋日K＋飆大底圖已就緒，停止復原重試")
                return
            wait = delays[min(idx, len(delays) - 1)]
            idx += 1
            logger.warning(
                "行情庫／日K／飆大底圖未就緒，%.0f 秒後重試 ensure_market_db", wait
            )
            time.sleep(wait)
            try:
                ensure_market_db()
            except Exception:
                logger.exception("背景 ensure_market_db 重試失敗")

    t = threading.Thread(target=_loop, daemon=True, name="db-recover-loop")
    t.start()
    return t


def start_early_biaoke_seed() -> threading.Thread:
    """不要等索引背景 60s＋schema：庫可讀就立刻種 1709／救 corrupt overlay＋私人。"""

    def _run():
        from config import get_db_path
        from import_health import db_quick_check_ok

        path = get_db_path()
        try:
            for delay in (0, 2, 5, 15, 30):
                if delay:
                    time.sleep(delay)
                try:
                    if not db_quick_check_ok(path, min_bytes=1):
                        ensure_market_db()
                        continue
                    force_seed_biaoke_baseline()
                    if _biaoke_ready(path):
                        return
                except Exception:
                    logger.exception("提早 seed／救 biaoke／私人失敗")
        finally:
            logger.info("提早 seed／救回結束，仍等索引背景寫入完成後再放行分K補抓")

    t = threading.Thread(target=_run, daemon=True, name="biaoke-early-seed")
    t.start()
    return t


def run_once():
    from main_runner import main as runner_main
    runner_main()


def run_web():
    # 健檢必須比任何 DB／重模組 import 更早綁埠。
    # wayne_db 等 import 若卡住或炸，Render /live 會一直 502 → update_failed 空轉。
    start_health_server(get_port())
    try:
        import threading
        from config import get_db_path
        from intraday_coverage import catch_up_intraday_if_missing, hold_boot_writes

        hold_boot_writes()
        threading.Thread(
            target=lambda: catch_up_intraday_if_missing(str(get_db_path() or "")),
            name="intraday-catchup",
            daemon=True,
        ).start()
    except Exception:
        logger.exception("分K背景補抓啟動失敗（不擋開機）")
    # 新版一上線就跟兩支話筒說「正在更新：…」（只 sendMessage，不搶 getUpdates）
    try:
        from bot_servers import push_phone_update_starting

        n_start = push_phone_update_starting()
        if n_start:
            logger.info("話筒正在更新推播 %s 人", n_start)
    except Exception:
        logger.exception("話筒正在更新推播失敗（不擋開機）")
    # 碟滿會讓 SQLite「database or disk is full」→ Failed。先清可重建出圖快取並排程週期掃。
    try:
        from disk_guard import ensure_disk_headroom, start_disk_guard

        # 開機只做緊急線巡檢；不准白天追高 free（午夜才例行清白名單）
        ensure_disk_headroom(force=False, mode="boot")
        start_disk_guard()
    except Exception:
        logger.exception("磁碟守衛啟動失敗")
    from wayne_db import ensure_core_schema
    from config import get_db_path, get_telegram_chat_id

    try:
        from tg_message_ttl import start_message_ttl_guard

        # Telegram 顯示 24h：只刪 Bot 自己寄出的；LOADING／busy 進行中不刪；不擋查股
        start_message_ttl_guard(db_path=get_db_path())
    except Exception:
        logger.exception("tg_message_ttl 守衛啟動失敗")

    db_path = get_db_path()
    # 開機閘只用便宜 SELECT 1；完整 quick_check 丟背景，避免卡死 /live（Render 5s）。
    from import_health import db_liveness_ok

    def _bg_theme_concepts():
        """背景補種子／精標 JSON（若缺）＋38 CONCEPT（失敗不擋開機／健檢）。"""
        try:
            time.sleep(12)
            import importlib.util
            from pathlib import Path as _P

            spec = importlib.util.spec_from_file_location(
                "bootstrap_theme_for_screener",
                _P(__file__).resolve().parent / "scripts" / "bootstrap_theme_for_screener.py",
            )
            mod = importlib.util.module_from_spec(spec)
            assert spec and spec.loader
            spec.loader.exec_module(mod)
            stats = mod.bootstrap(get_db_path())
            logger.info(
                "theme bootstrap 完成 seed=%s tagged=%s concepts=%s",
                stats.get("seed_after"),
                stats.get("tagged_after"),
                (stats.get("concepts") or {}).get("seed_n"),
            )
        except Exception:
            logger.exception("theme CONCEPT 背景掛載失敗（不擋開機）")

    if db_liveness_ok(db_path, min_bytes=1):
        logger.info("行情庫已就緒，背景確認／救回日K＋飆大 overlay 後啟動聽筒")
        threading.Thread(target=ensure_market_db, daemon=True, name="db-ensure").start()
        # Release 空表常見：立刻 seed＋corrupt 救回，不准等索引延遲
        start_early_biaoke_seed()
        threading.Thread(
            target=_bg_theme_concepts, daemon=True, name="theme-concepts"
        ).start()
        if not _market_db_ready(db_path):
            start_market_db_recovery_loop()
    elif os.getenv("RENDER") or render_lite_boot():
        logger.info("Render 冷啟：背景下載／救回行情庫，先開聽筒（避免阻塞健檢與 deploy）")
        threading.Thread(target=ensure_market_db, daemon=True, name="db-ensure").start()
        start_early_biaoke_seed()
        threading.Thread(
            target=_bg_theme_concepts, daemon=True, name="theme-concepts"
        ).start()
        # 不准開機一次失敗就永遠 db_ok=false／biaoke 空／缺 daily_quotes（wal 殘留／下載中斷）
        start_market_db_recovery_loop()
    else:
        logger.info("行情庫尚未就緒，先下載／救回再啟動聽筒")
        ensure_market_db()
        start_early_biaoke_seed()
        if not _market_db_ready(db_path):
            start_market_db_recovery_loop()
    logger.info("啟動 Telegram 聽筒（資料庫索引改背景執行，避免重啟後按鈕無回應）")

    # boot grace／watchdog 首次睡眠仍 600s；索引再晚 180s，避免同一分鐘雙重寫庫互卡
    index_delay_s = 780 if render_lite_boot() else 0
    backfill_delay_s = 900 if render_lite_boot() else 0
    if not render_lite_boot() and os.getenv("RENDER"):
        index_delay_s = 60
        backfill_delay_s = 180

    def _db_index_background():
        try:
            # 先強制種飆大／救私人，不准卡在 60s sleep＋schema 之後才做
            try:
                force_seed_biaoke_baseline()
            except Exception:
                logger.exception("索引背景開頭 force_seed 失敗")
            try:
                from data_hygiene import run_boot_data_hygiene

                hy = run_boot_data_hygiene(str(get_db_path() or ""))
                logger.info("開機資料衛生 ok=%s aborted=%s", hy.get("ok"), hy.get("aborted"))
            except Exception:
                logger.exception("開機資料衛生失敗（不擋服務）")
            if index_delay_s > 0:
                logger.info("Render：延後 %.0f 秒再建資料庫索引", index_delay_s)
                time.sleep(index_delay_s)
            logger.info("背景：檢查資料庫索引（大檔可能要一兩分鐘）")
            ensure_core_schema(get_db_path())
            try:
                from universe import restore_universe_if_wiped

                n_u = restore_universe_if_wiped(get_db_path())
                if n_u:
                    logger.warning("啟動時母體全被關掉，已重新打開 %s 檔", n_u)
            except Exception:
                logger.exception("母體自癒失敗")
            from quote_integrity import ensure_quote_integrity

            stats = ensure_quote_integrity(get_db_path())
            if any(int(v or 0) for v in stats.values()):
                logger.info("啟動清假資料：%s", stats)
            logger.info("背景：資料庫索引完成")
            try:
                # 股→張修好後盤上仍可能留「股當張」殘值（例如 2724 自營 -382 股被畫成 -382 張）。
                from chips import (
                    backfill_chips,
                    rebake_share_as_lot_chip_dates,
                    scrub_share_as_lot_residue_offline,
                )

                n_zero = scrub_share_as_lot_residue_offline(get_db_path())
                if n_zero:
                    logger.warning("啟動籌碼股當張離線歸零 %s 列", n_zero)
                extra_wait = max(0.0, float(backfill_delay_s) - float(index_delay_s))
                if extra_wait > 0:
                    logger.info(
                        "Render：法人缺日補齊再延後 %.0f 秒，避開開機寫庫高峰",
                        extra_wait,
                    )
                    time.sleep(extra_wait)
                bf = backfill_chips(
                    get_db_path(),
                    days=90,
                    sleep_s=0.4,
                    skip_filled=True,
                    max_fetch=5,
                )
                logger.info("啟動法人缺日補齊（已有籌碼日跳過）：%s", bf)
                rb = rebake_share_as_lot_chip_dates(
                    get_db_path(),
                    since_ymd="20260101",
                    ignore_verified=False,
                )
                logger.info("啟動法人殘值日重抓：%s", rb)
                try:
                    from vol_zone_chart import scrub_daily_quotes_share_volumes

                    vol_scrub = scrub_daily_quotes_share_volumes(
                        get_db_path(), since_ymd="20200101"
                    )
                    if int(vol_scrub.get("n") or 0):
                        logger.warning(
                            "啟動日K量股→張治癒 %s 列 stocks=%s",
                            vol_scrub.get("n"),
                            vol_scrub.get("stocks"),
                        )
                except Exception:
                    logger.exception("啟動日K量股→張治癒失敗")
            except Exception:
                logger.exception("啟動法人近窗重抓失敗")
            try:
                # 開市日且仍未開盤：補偷記當日盤勢（不推話筒）。開盤後略過。
                from biaoke_forecast import record_twii_session_preopen
                from config import taipei_today_str

                sess = record_twii_session_preopen(get_db_path(), taipei_today_str()) or {}
                if sess.get("skipped"):
                    logger.info(
                        "啟動當日盤勢略過 as_of=%s reason=%s",
                        sess.get("as_of"),
                        sess.get("skipped"),
                    )
                else:
                    logger.info(
                        "啟動當日盤勢落檔 as_of=%s key=%s",
                        sess.get("as_of"),
                        sess.get("key"),
                    )
            except Exception:
                logger.exception("啟動當日盤勢落檔失敗")
            try:
                import sqlite3

                from emerging_quotes import sync_emerging_quotes
                from import_health import MIN_EM

                dbp = get_db_path()
                conn = sqlite3.connect(dbp, timeout=8.0)
                conn.execute("PRAGMA journal_size_limit=67108864")
                try:
                    thin = [
                        str(d)
                        for d, n in conn.execute(
                            """
                            SELECT date, COUNT(*) FROM emerging_quotes
                            WHERE date >= '20260801'
                            GROUP BY date
                            HAVING COUNT(*) < ?
                            ORDER BY date
                            """,
                            (int(MIN_EM),),
                        ).fetchall()
                    ]
                finally:
                    conn.close()
                for day in thin[-10:]:
                    em = sync_emerging_quotes(dbp, cap=day)
                    logger.info("啟動興櫃半套補齊 %s：%s", day, em)
            except Exception:
                logger.exception("啟動興櫃半套補齊失敗")
            try:
                force_seed_biaoke_baseline()
                from biaoke_link import link_biaoke_db

                n_link = link_biaoke_db(get_db_path())
                if n_link.get("mentions"):
                    logger.info(
                        "飆大公開文連到行情庫 mentions=%s stocks=%s",
                        n_link.get("mentions"),
                        n_link.get("stocks"),
                    )
                from biaoke_walk import enqueue_missing_quote_months, walk_biaoke_posts

                n_walk = walk_biaoke_posts(get_db_path(), fetch_missing=False)
                n_q = enqueue_missing_quote_months(get_db_path())
                logger.info(
                    "飆大連續讀 facts=%s with_bar=%s missing=%s fetched_months=%s queued_months=%s",
                    n_walk.get("facts"),
                    n_walk.get("with_bar"),
                    n_walk.get("missing"),
                    n_walk.get("fetched_months"),
                    n_q,
                )
            except Exception:
                logger.exception("飆大 1709 overlay／私人救回失敗")
            try:
                from company_events import ensure_events_loaded

                n_ev = ensure_events_loaded(get_db_path())
                logger.info("公司行事建檔 %s 列", n_ev)
            except Exception:
                logger.exception("公司行事建檔失敗")
        except Exception:
            logger.exception("背景資料庫索引失敗")
        finally:
            try:
                from intraday_coverage import mark_boot_writes_ready

                mark_boot_writes_ready()
                logger.info("開機重寫結束，放行分K補抓")
            except Exception:
                logger.exception("開機寫入協調放行失敗")

    threading.Thread(target=_db_index_background, daemon=True, name="db-index").start()

    def _warm_company_events():
        """不要等索引延遲：#183 合進去後表是空的，查 2383 會沒有「今日法說」。"""
        try:
            time.sleep(8)
            from company_events import ensure_events_loaded

            n_ev = ensure_events_loaded(get_db_path())
            logger.info("公司行事建檔 %s 列", n_ev)
        except Exception:
            logger.exception("公司行事建檔失敗")

    threading.Thread(target=_warm_company_events, daemon=True, name="company-events").start()

    def _restore_teach_kit_bg():
        """Redeploy／週末：DB 列在、PNG 不見時背景補 trio；不准擋 /health。"""
        try:
            time.sleep(12)
            from biaoke_level_learn import maybe_restore_teach_kit, teach_kit_needs_restore

            dbp = get_db_path()
            if not teach_kit_needs_restore(dbp):
                logger.info("教具缺檔補渲略過：檔齊或無列")
                return
            try:
                from wayne_navigator import run_mpl_paint

                stats = run_mpl_paint(lambda: maybe_restore_teach_kit(dbp))
            except Exception:
                stats = maybe_restore_teach_kit(dbp)
            logger.info("教具缺檔補渲：%s", stats)
        except Exception:
            logger.exception("教具缺檔補渲失敗")

    threading.Thread(
        target=_restore_teach_kit_bg, daemon=True, name="teach-kit-restore"
    ).start()
    start_market_backfill(delay_s=backfill_delay_s)
    if daily_scheduler_enabled():
        start_daily_scheduler()
        try:
            from biaoke_ingest import start_biaoke_poller

            start_biaoke_poller()
        except Exception:
            logger.exception("飆大輪詢沒開起來")
        try:
            from biaoke_walk import start_quote_month_backfill

            start_quote_month_backfill(delay_s=max(45.0, float(backfill_delay_s or 0) + 20.0))
        except Exception:
            logger.exception("官方日K缺月背景補沒開起來")
    start_watchdog()

    token = get_telegram_token()
    if token and not skip_telegram_polling():
        logger.info("載入 Telegram 模組（尚未出圖，先開聽筒）")
        from bot_servers import WayneTelegramBot

        logger.info("正在啟動 Telegram 聽筒")
        bot = WayneTelegramBot(token=token, chat_id=get_telegram_chat_id(), db_path=get_db_path())

        if skip_chart_warmup():
            logger.info("略過啟動出圖預熱（Render／WAYNE_SKIP_CHART_WARMUP）")
        else:

            def _warmup_charts():
                try:
                    # 字型＋輕量 Agg 必走單一 paint worker；不准裸線搶 _MPL_RENDER_LOCK
                    # （第一檔 wait_for 會把等鎖算進逾時 → 假 TimedOut／殘缺重試）。
                    logger.info("背景預熱出圖（字型＋Agg＋南亞卡，經 paint worker）")
                    from wayne_navigator import (
                        NavigatorEngine,
                        prewarm_card_fonts,
                        render_decision_card_png,
                        run_mpl_paint,
                        unique_chart_path,
                        _close_lookup_figure,
                        _new_lookup_figure,
                        _savefig_lookup_png,
                    )

                    prewarm_card_fonts()

                    from config import get_charts_dir

                    charts_dir = get_charts_dir()
                    os.makedirs(charts_dir, exist_ok=True)

                    def _tiny_agg():
                        path = os.path.join(charts_dir, "_boot_warm.jpg")
                        fig = _new_lookup_figure((1.2, 1.2), 72, "#ffffff")
                        try:
                            ax = fig.add_subplot(111)
                            ax.plot([0, 1], [0, 1], color="#333333")
                            ax.set_axis_off()
                            _savefig_lookup_png(fig, path, 72)
                        finally:
                            _close_lookup_figure(fig)
                        try:
                            if os.path.isfile(path):
                                os.remove(path)
                        except Exception:
                            pass
                        return True

                    run_mpl_paint(_tiny_agg)

                    # 重模組／決策卡資料在 paint 外暖，不堵 worker。
                    try:
                        import three_in_one_chart  # noqa: F401
                        import vol_zone_chart  # noqa: F401
                    except Exception:
                        logger.debug("查股重模組預熱略過", exc_info=True)

                    db = get_db_path()
                    card = NavigatorEngine(db).get_decision_card(
                        "1303", lookback=20, merge_live=False
                    )
                    card_ok = False
                    if isinstance(card, dict) and not card.get("error"):
                        card.pop("_ohlc", None)
                        out = unique_chart_path(charts_dir, "1303", "warm", "boot")

                        def _warm_card():
                            return render_decision_card_png(card, out)

                        painted = run_mpl_paint(_warm_card)
                        card_ok = bool(painted and os.path.isfile(painted))
                        try:
                            if card_ok:
                                os.remove(painted)
                        except Exception:
                            pass
                    logger.info(
                        "出圖預熱完成 fonts=1 tiny_agg=1 card=%s",
                        int(card_ok),
                    )
                except Exception:
                    logger.exception("出圖預熱失敗")

            threading.Thread(target=_warmup_charts, daemon=True, name="chart-warmup").start()
        bot.run_polling()
    elif token:
        logger.info("WAYNE_SKIP_POLLING：不搶 Render 的 Telegram 輪詢，僅保留寄訊與 /health")
        while True:
            time.sleep(3600)
    else:
        logger.warning("未設定 TELEGRAM_BOT_TOKEN，僅維持 /health 以通過 Render 健康檢查。")
        while True:
            time.sleep(3600)


def main():
    try:
        if is_once_mode():
            from config import job_kind

            logger.info("執行模式：一次性工作 %s", job_kind())
            run_once()
        else:
            logger.info("執行模式：常駐 Web + Telegram 互動（Render）")
            run_web()
    except KeyboardInterrupt:
        print("\n[WayneBot] 收到使用者中斷信號，安全退出。")
        sys.exit(0)


if __name__ == "__main__":
    main()
