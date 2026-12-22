# -*- coding: utf-8 -*-
"""行情庫壞資料冪等自清、舊壞檔 keep_best 回收、WAL 截斷。

清庫與刪檔前必須 PRAGMA quick_check == ok。官方除權息列不准刪。
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from taiwan_market import TW_EQUITY_INDEX_SYMBOLS
from wave_price_basis import heuristic_matches_raw_gap

logger = logging.getLogger("WayneBot.DataHygiene")
_TAIPEI = timezone(timedelta(hours=8))
JOURNAL_SIZE_LIMIT = 67108864
WAL_TRUNCATE_BYTES = 128 * 1024 * 1024
SIGNIFICANT_GAP = 0.08
_STATUS_NAME = "data_hygiene_status.json"
_LAST: Dict[str, Any] = {
    "dirty_pct_remaining": None,
    "fake_heuristic_remaining": None,
    "corrupt_files_count": None,
    "last_hygiene_ok": None,
    "last_hygiene_at": None,
    "twii_sunday_rows_remaining": None,
    "last_twii_sunday_removed": None,
}
_INT_STATUS_KEYS = (
    "dirty_pct_remaining",
    "fake_heuristic_remaining",
    "corrupt_files_count",
    "twii_sunday_rows_remaining",
    "last_twii_sunday_removed",
)


def _ymd(value: Any) -> str:
    return "".join(ch for ch in str(value or "") if ch.isdigit())[:8]


def _connect(db_path: str, *, timeout: float = 30.0, busy_ms: int = 30000) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=float(timeout))
    conn.execute(f"PRAGMA busy_timeout={int(busy_ms)}")
    conn.execute(f"PRAGMA journal_size_limit={int(JOURNAL_SIZE_LIMIT)}")
    return conn


def quick_check_ok(db_path: str) -> bool:
    if not db_path or not os.path.isfile(db_path):
        return False
    conn = None
    try:
        conn = _connect(db_path)
        row = conn.execute("PRAGMA quick_check").fetchone()
        return bool(row) and str(row[0]) == "ok"
    except sqlite3.Error:
        return False
    finally:
        if conn is not None:
            conn.close()


def _official_refs(conn: sqlite3.Connection) -> Dict[Tuple[str, str], float]:
    refs: Dict[Tuple[str, str], float] = {}
    try:
        rows = conn.execute(
            """
            SELECT stock_id, ex_date, ref_price, ifnull(source, '')
            FROM ex_rights
            WHERE COALESCE(ref_price, 0) > 0
              AND ifnull(source, '') != 'heuristic_gap'
            """
        ).fetchall()
    except sqlite3.Error:
        return refs
    for sid, day, ref, _src in rows:
        try:
            refs[(str(sid), _ymd(day))] = float(ref)
        except (TypeError, ValueError):
            continue
    return refs


def _official_pct_matches(close: float, ref: float, pct: float) -> bool:
    if ref <= 0 or close <= 0:
        return False
    expected = (close - ref) / ref * 100.0
    return abs(float(pct) - expected) <= 0.2


def _iter_dirty_pct(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
    refs = _official_refs(conn)
    rows = conn.execute(
        """
        SELECT rowid, stock_id, date, close, pct_change, ifnull(source, '')
        FROM daily_quotes
        WHERE close > 0
        ORDER BY stock_id, replace(date, '-', '')
        """
    ).fetchall()
    dirty: List[Dict[str, Any]] = []
    prev_sid = None
    prev_close = None
    for rowid, sid, day, close, pct, source in rows:
        sid = str(sid)
        day_s = _ymd(day)
        try:
            close_f = float(close)
        except (TypeError, ValueError):
            prev_sid, prev_close = sid, None
            continue
        if sid != prev_sid:
            prev_sid, prev_close = sid, close_f
            continue
        if prev_close and prev_close > 0 and pct is not None:
            calc = (close_f - prev_close) / prev_close * 100.0
            try:
                stored = float(pct)
            except (TypeError, ValueError):
                stored = None
            if stored is not None and abs(calc) < 3.0 and abs(stored) > 10.0:
                ref = refs.get((sid, day_s))
                if not (ref and _official_pct_matches(close_f, ref, stored)):
                    dirty.append({
                        "rowid": int(rowid),
                        "stock_id": sid,
                        "date": day_s,
                        "prev_close": prev_close,
                        "close": close_f,
                        "calc_pct": round(calc, 2),
                        "pct_change": stored,
                        "source": source,
                    })
        prev_close = close_f
    return dirty


def count_dirty_pct_change(db_path: str) -> int:
    conn = _connect(db_path)
    try:
        return len(_iter_dirty_pct(conn))
    finally:
        conn.close()


def clean_dirty_pct_change(db_path: str, apply: bool = False) -> Dict[str, Any]:
    """把與前後收盤嚴重背離、且無官方參考價吻合的 pct_change 改回真實漲跌幅。"""
    if apply and not quick_check_ok(db_path):
        logger.error("pct cleanup aborted: PRAGMA quick_check != ok")
        return {
            "dirty_before": 0,
            "updated": 0,
            "dirty_remaining": -1,
            "sample": [],
            "dirty_rows": [],
            "apply": True,
            "aborted": True,
        }
    conn = _connect(db_path)
    try:
        dirty = _iter_dirty_pct(conn)
        updated = 0
        if apply and dirty:
            conn.execute("BEGIN")
            for row in dirty:
                conn.execute(
                    "UPDATE daily_quotes SET pct_change=? WHERE rowid=?",
                    (row["calc_pct"], row["rowid"]),
                )
                updated += 1
            conn.commit()
        remaining = len(_iter_dirty_pct(conn)) if apply else len(dirty)
        return {
            "dirty_before": len(dirty),
            "updated": updated if apply else 0,
            "dirty_remaining": remaining,
            "sample": dirty[:10],
            "dirty_rows": dirty,
            "apply": bool(apply),
        }
    except Exception:
        try:
            conn.rollback()
        except sqlite3.Error:
            pass
        raise
    finally:
        conn.close()


def _quote_pair(conn: sqlite3.Connection, sid: str, day: str) -> Optional[Tuple[float, float, float]]:
    rows = conn.execute(
        """
        SELECT replace(date, '-', ''), close, open
        FROM daily_quotes
        WHERE stock_id=? AND replace(date, '-', '')<=? AND close>0
        ORDER BY replace(date, '-', '') DESC
        LIMIT 2
        """,
        (str(sid), _ymd(day)),
    ).fetchall()
    if len(rows) < 2 or _ymd(rows[0][0]) != _ymd(day):
        return None
    try:
        event_close = float(rows[0][1])
        event_open = float(rows[0][2] or 0)
        prev_close = float(rows[1][1])
    except (TypeError, ValueError):
        return None
    if prev_close <= 0 or event_close <= 0:
        return None
    return prev_close, event_close, event_open


def _gap_significant(prev_close: float, event_close: float, event_open: float) -> bool:
    if prev_close <= 0:
        return False
    if abs(event_close / prev_close - 1.0) >= SIGNIFICANT_GAP:
        return True
    if event_open > 0 and abs(event_open / prev_close - 1.0) >= SIGNIFICANT_GAP:
        return True
    return False


def _heuristic_row_is_real(conn: sqlite3.Connection, sid: str, day: str, factor: float) -> Optional[bool]:
    """True 真實、False 假列、None 缺柱無法判定（保留）。"""
    pair = _quote_pair(conn, sid, day)
    if pair is None:
        return None
    prev_close, event_close, event_open = pair
    if not _gap_significant(prev_close, event_close, event_open):
        return False
    if heuristic_matches_raw_gap(factor, prev_close, event_close):
        return True
    if event_open > 0 and heuristic_matches_raw_gap(factor, prev_close, event_open):
        return True
    return False


def _iter_fake_heuristics(conn: sqlite3.Connection) -> Tuple[List[Dict[str, Any]], int, int]:
    rows = conn.execute(
        """
        SELECT rowid, stock_id, ex_date, factor, kind
        FROM ex_rights
        WHERE source='heuristic_gap'
        """
    ).fetchall()
    fake: List[Dict[str, Any]] = []
    kept = 0
    unknown = 0
    for rowid, sid, day, factor, kind in rows:
        try:
            fac = float(factor)
        except (TypeError, ValueError):
            fac = 0.0
        verdict = _heuristic_row_is_real(conn, str(sid), str(day), fac)
        if verdict is False:
            fake.append({
                "rowid": int(rowid),
                "stock_id": str(sid),
                "ex_date": _ymd(day),
                "factor": fac,
                "kind": kind,
            })
        elif verdict is True:
            kept += 1
        else:
            unknown += 1
            kept += 1
    return fake, kept, unknown


def count_fake_heuristic_gaps(db_path: str) -> int:
    conn = _connect(db_path)
    try:
        fake, _kept, _unknown = _iter_fake_heuristics(conn)
        return len(fake)
    finally:
        conn.close()


def _protection_snapshot(conn: sqlite3.Connection) -> Dict[str, Any]:
    official = int(conn.execute(
        "SELECT COUNT(*) FROM ex_rights WHERE ifnull(source, '') != 'heuristic_gap'"
    ).fetchone()[0])
    protected = {}
    for sid in ("3078", "9958", "3529"):
        protected[sid] = [
            {
                "ex_date": _ymd(day),
                "kind": kind,
                "factor": factor,
                "source": source,
            }
            for day, kind, factor, source in conn.execute(
                """
                SELECT ex_date, kind, factor, ifnull(source, '')
                FROM ex_rights WHERE stock_id=? ORDER BY ex_date
                """,
                (sid,),
            ).fetchall()
        ]
    return {"official_count": official, "protected": protected}


def clean_fake_heuristic_gaps(db_path: str, apply: bool = False) -> Dict[str, Any]:
    """只刪 source='heuristic_gap' 且對不上當日原始跳空的假列。"""
    if apply and not quick_check_ok(db_path):
        logger.error("heuristic cleanup aborted: PRAGMA quick_check != ok")
        return {
            "heuristic_before": 0,
            "removed": 0,
            "would_remove": 0,
            "kept_real": 0,
            "unknown_kept": 0,
            "heuristic_after": 0,
            "fake_remaining": -1,
            "official_before": 0,
            "official_after": 0,
            "protected_before": {},
            "protected_after": {},
            "apply": True,
            "aborted": True,
        }
    conn = _connect(db_path)
    try:
        before_total = int(conn.execute(
            "SELECT COUNT(*) FROM ex_rights WHERE source='heuristic_gap'"
        ).fetchone()[0])
        before_prot = _protection_snapshot(conn)
        fake, kept, unknown = _iter_fake_heuristics(conn)
        deleted = 0
        if apply and fake:
            conn.execute("BEGIN")
            for row in fake:
                conn.execute(
                    "DELETE FROM ex_rights WHERE rowid=? AND source='heuristic_gap'",
                    (row["rowid"],),
                )
                deleted += 1
            conn.commit()
        after_total = int(conn.execute(
            "SELECT COUNT(*) FROM ex_rights WHERE source='heuristic_gap'"
        ).fetchone()[0])
        after_prot = _protection_snapshot(conn)
        fake_after, kept_after, unknown_after = _iter_fake_heuristics(conn)
        return {
            "heuristic_before": before_total,
            "removed": deleted if apply else 0,
            "would_remove": len(fake),
            "kept_real": kept_after if apply else kept,
            "unknown_kept": unknown_after if apply else unknown,
            "heuristic_after": after_total,
            "fake_remaining": len(fake_after) if apply else len(fake),
            "official_before": before_prot["official_count"],
            "official_after": after_prot["official_count"],
            "protected_before": before_prot["protected"],
            "protected_after": after_prot["protected"],
            "apply": bool(apply),
        }
    except Exception:
        try:
            conn.rollback()
        except sqlite3.Error:
            pass
        raise
    finally:
        conn.close()


def _monday_was_closed(conn: sqlite3.Connection, monday: str) -> bool:
    """只有日 K 覆蓋得到、前後都有資料而當天沒有，才算週一確實沒開盤。"""
    try:
        first, last, n = conn.execute(
            "SELECT MIN(date), MAX(date), SUM(date=?) FROM daily_quotes", (monday,)
        ).fetchone()
    except sqlite3.Error:
        return False
    return bool(first) and not n and _ymd(first) < monday < _ymd(last)


def clean_twii_sunday_rows(conn: sqlite3.Connection) -> Dict[str, int]:
    """刪台股指數的週日假列。週一有開盤卻沒有週一列者，可能是唯一一份資料，保留並告警。"""
    try:
        rows = conn.execute(
            "SELECT rowid, symbol, date FROM index_daily WHERE symbol IN (%s)"
            % ",".join("?" * len(TW_EQUITY_INDEX_SYMBOLS)),
            tuple(TW_EQUITY_INDEX_SYMBOLS),
        ).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc).lower():
            raise
        return {"removed": 0, "remaining": 0}
    have = {(str(sym), _ymd(day)) for _rowid, sym, day in rows}
    drop: List[Tuple[int]] = []
    kept = 0
    for rowid, sym, day in rows:
        try:
            parsed = datetime.strptime(_ymd(day), "%Y%m%d")
        except ValueError:
            continue
        if parsed.weekday() != 6:
            continue
        monday = (parsed + timedelta(days=1)).strftime("%Y%m%d")
        if (str(sym), monday) in have or _monday_was_closed(conn, monday):
            drop.append((int(rowid),))
        else:
            kept += 1
            logger.warning("index_daily 週日列保留（沒有對應週一列可取代） symbol=%s date=%s", sym, _ymd(day))
    if drop:
        with conn:
            conn.executemany("DELETE FROM index_daily WHERE rowid=?", drop)
    return {"removed": len(drop), "remaining": kept}


def _corrupt_candidates(db_path: str, min_age_days: int) -> List[Dict[str, Any]]:
    live = os.path.abspath(str(db_path))
    directory = os.path.dirname(live) or "."
    prefix = os.path.basename(live) + ".corrupt-"
    cutoff = time.time() - max(0, int(min_age_days)) * 86400
    found: List[Dict[str, Any]] = []
    try:
        names = os.listdir(directory)
    except OSError:
        return found
    for name in names:
        if not name.startswith(prefix):
            continue
        if name.endswith("-wal") or name.endswith("-shm"):
            continue
        path = os.path.join(directory, name)
        if os.path.abspath(path) == live or not os.path.isfile(path):
            continue
        try:
            st = os.stat(path)
        except OSError:
            continue
        if st.st_mtime > cutoff:
            continue
        found.append({
            "name": name,
            "path": path,
            "bytes": int(st.st_size),
            "mb": round(st.st_size / (1024 * 1024), 2),
            "mtime": st.st_mtime,
        })
    found.sort(key=lambda row: row["bytes"], reverse=True)
    return found


def count_corrupt_files(db_path: str) -> int:
    live = os.path.abspath(str(db_path or ""))
    directory = os.path.dirname(live) or "."
    prefix = os.path.basename(live) + ".corrupt-"
    n = 0
    try:
        names = os.listdir(directory)
    except OSError:
        return 0
    for name in names:
        if name.startswith(prefix) and not name.endswith("-wal") and not name.endswith("-shm"):
            n += 1
    return n


def cleanup_old_corrupt_dbs(
    db_path: str,
    apply: bool = False,
    min_age_days: int = 7,
    *,
    quick_check_passed: bool = False,
) -> Dict[str, Any]:
    """keep_best：舊壞檔只留最大 1 份。未通過 quick_check 不准刪。"""
    if not quick_check_passed:
        if not quick_check_ok(db_path):
            logger.error("corrupt cleanup aborted: live db quick_check is not ok")
            return {"ok": False, "reason": "quick_check_failed", "deleted": [], "kept": None}
    candidates = _corrupt_candidates(db_path, min_age_days)
    kept = candidates[0] if candidates else None
    victims = candidates[1:] if len(candidates) > 1 else []
    deleted = []
    reclaimed = 0
    if apply:
        for row in victims:
            try:
                os.remove(row["path"])
                deleted.append(row["name"])
                reclaimed += int(row["bytes"])
            except OSError as exc:
                logger.warning("corrupt delete failed name=%s err=%s", row["name"], exc)
    else:
        deleted = [row["name"] for row in victims]
        reclaimed = sum(int(row["bytes"]) for row in victims)
    logger.info(
        "corrupt keep_best apply=%s kept=%s kept_mb=%s delete=%s reclaim_mb=%.2f",
        bool(apply),
        None if not kept else kept["name"],
        None if not kept else kept["mb"],
        deleted,
        reclaimed / (1024 * 1024),
    )
    return {
        "ok": True,
        "apply": bool(apply),
        "kept": None if not kept else kept["name"],
        "kept_mb": None if not kept else kept["mb"],
        "deleted": deleted,
        "reclaim_mb": round(reclaimed / (1024 * 1024), 2),
        "candidates": len(candidates),
    }


def _wal_bytes(db_path: str) -> int:
    wal = str(db_path) + "-wal"
    try:
        return int(os.path.getsize(wal))
    except OSError:
        return 0


def checkpoint_wal(db_path: str) -> Dict[str, Any]:
    before = _wal_bytes(db_path)
    passive = None
    truncated = None
    conn = None
    try:
        conn = _connect(db_path)
        row = conn.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
        if row:
            passive = (int(row[0]), int(row[1]), int(row[2]))
        logger.info(
            "wal_checkpoint(PASSIVE) before_mb=%.2f result=%s",
            before / (1024 * 1024),
            passive,
        )
    except Exception as exc:
        logger.warning("wal_checkpoint(PASSIVE) failed: %s", exc)
    finally:
        if conn is not None:
            conn.close()
    mid = _wal_bytes(db_path)
    if mid > WAL_TRUNCATE_BYTES:
        conn = None
        try:
            conn = sqlite3.connect(str(db_path), timeout=3.0)
            conn.execute("PRAGMA busy_timeout=3000")
            conn.execute(f"PRAGMA journal_size_limit={int(JOURNAL_SIZE_LIMIT)}")
            row = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            if row:
                truncated = (int(row[0]), int(row[1]), int(row[2]))
            logger.info(
                "wal_checkpoint(TRUNCATE) wal_mb=%.2f result=%s",
                mid / (1024 * 1024),
                truncated,
            )
        except Exception as exc:
            logger.warning("wal_checkpoint(TRUNCATE) failed: %s", exc)
        finally:
            if conn is not None:
                conn.close()
    after = _wal_bytes(db_path)
    logger.info(
        "wal size before_mb=%.2f after_mb=%.2f passive=%s truncate=%s",
        before / (1024 * 1024),
        after / (1024 * 1024),
        passive,
        truncated,
    )
    return {
        "before_mb": round(before / (1024 * 1024), 2),
        "after_mb": round(after / (1024 * 1024), 2),
        "passive": passive,
        "truncate": truncated,
    }


def _status_path(db_path: str) -> str:
    parent = os.path.dirname(os.path.abspath(str(db_path or ""))) or "."
    return os.path.join(parent, _STATUS_NAME)


def _write_status(db_path: str, payload: Dict[str, Any]) -> None:
    _LAST.update(payload)
    try:
        with open(_status_path(db_path), "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False)
    except OSError as exc:
        logger.warning("hygiene status write failed: %s", exc)


def health_hygiene_summary(db_path: str = "") -> Dict[str, Any]:
    """健檢用輕量摘要。不跑 quick_check，不回路徑或個股。"""
    out = {
        "dirty_pct_remaining": _LAST.get("dirty_pct_remaining"),
        "fake_heuristic_remaining": _LAST.get("fake_heuristic_remaining"),
        "corrupt_files_count": _LAST.get("corrupt_files_count"),
        "last_hygiene_ok": _LAST.get("last_hygiene_ok"),
        "last_hygiene_at": _LAST.get("last_hygiene_at"),
        "twii_sunday_rows_remaining": _LAST.get("twii_sunday_rows_remaining"),
        "last_twii_sunday_removed": _LAST.get("last_twii_sunday_removed"),
    }
    path = str(db_path or "")
    if path:
        try:
            with open(_status_path(path), encoding="utf-8") as fh:
                saved = json.load(fh)
            if isinstance(saved, dict):
                for key in out:
                    if saved.get(key) is not None or key.startswith("last_"):
                        out[key] = saved.get(key)
        except (OSError, ValueError, TypeError):
            pass
        try:
            out["corrupt_files_count"] = count_corrupt_files(path)
        except Exception:
            pass
    for key in _INT_STATUS_KEYS:
        if out[key] is None:
            out[key] = -1
        else:
            try:
                out[key] = int(out[key])
            except (TypeError, ValueError):
                out[key] = -1
    return out


def run_boot_data_hygiene(db_path: str) -> Dict[str, Any]:
    """開機背景維護。單步失敗不拋出。quick_check 非 ok 則不清庫、不刪檔。"""
    result: Dict[str, Any] = {"ok": False, "aborted": False}
    now = datetime.now(_TAIPEI).isoformat(timespec="seconds")
    try:
        if not quick_check_ok(db_path):
            logger.error("boot hygiene aborted: PRAGMA quick_check != ok")
            result["aborted"] = True
            _write_status(db_path, {
                "dirty_pct_remaining": health_hygiene_summary(db_path).get("dirty_pct_remaining"),
                "fake_heuristic_remaining": health_hygiene_summary(db_path).get("fake_heuristic_remaining"),
                "corrupt_files_count": count_corrupt_files(db_path),
                "last_hygiene_ok": False,
                "last_hygiene_at": now,
                "twii_sunday_rows_remaining": health_hygiene_summary(db_path).get("twii_sunday_rows_remaining"),
                "last_twii_sunday_removed": 0,
            })
            return result
    except Exception:
        logger.exception("boot hygiene quick_check failed")
        result["aborted"] = True
        return result

    try:
        dirty_n = count_dirty_pct_change(db_path)
        if dirty_n:
            result["pct"] = clean_dirty_pct_change(db_path, apply=True)
        else:
            result["pct"] = {"dirty_before": 0, "updated": 0, "dirty_remaining": 0}
            logger.info("boot hygiene pct already clean")
    except Exception:
        logger.exception("boot hygiene pct cleanup failed")

    try:
        fake_n = count_fake_heuristic_gaps(db_path)
        if fake_n:
            result["heuristic"] = clean_fake_heuristic_gaps(db_path, apply=True)
        else:
            result["heuristic"] = {"fake_remaining": 0, "removed": 0}
            logger.info("boot hygiene heuristic already clean")
    except Exception:
        logger.exception("boot hygiene heuristic cleanup failed")

    try:
        conn = _connect(db_path)
        try:
            result["twii_sunday"] = clean_twii_sunday_rows(conn)
        finally:
            conn.close()
        logger.info("boot hygiene twii sunday %s", result["twii_sunday"])
    except Exception:
        logger.exception("boot hygiene twii sunday cleanup failed")

    try:
        result["corrupt"] = cleanup_old_corrupt_dbs(
            db_path, apply=True, min_age_days=7, quick_check_passed=True
        )
    except Exception:
        logger.exception("boot hygiene corrupt cleanup failed")

    try:
        result["wal"] = checkpoint_wal(db_path)
    except Exception:
        logger.exception("boot hygiene wal checkpoint failed")

    try:
        dirty_left = count_dirty_pct_change(db_path)
        fake_left = count_fake_heuristic_gaps(db_path)
        corrupt_n = count_corrupt_files(db_path)
        ok = dirty_left == 0 and fake_left == 0
        result["ok"] = ok
        _write_status(db_path, {
            "dirty_pct_remaining": dirty_left,
            "fake_heuristic_remaining": fake_left,
            "corrupt_files_count": corrupt_n,
            "last_hygiene_ok": ok,
            "last_hygiene_at": now,
            "twii_sunday_rows_remaining": (result.get("twii_sunday") or {}).get("remaining"),
            "last_twii_sunday_removed": (result.get("twii_sunday") or {}).get("removed"),
        })
    except Exception:
        logger.exception("boot hygiene status refresh failed")
    return result


def _print_pct(stats: Dict[str, Any]) -> None:
    print(
        "pct dirty_before=%s updated=%s dirty_remaining=%s"
        % (stats.get("dirty_before"), stats.get("updated"), stats.get("dirty_remaining"))
    )
    for row in list(stats.get("sample") or [])[:10]:
        print(
            "pct sample %s %s prev=%s close=%s calc=%s stored=%s source=%s"
            % (
                row.get("stock_id"), row.get("date"), row.get("prev_close"), row.get("close"),
                row.get("calc_pct"), row.get("pct_change"), row.get("source"),
            )
        )


def _print_heuristic(stats: Dict[str, Any]) -> None:
    print(
        "heuristic before=%s would_remove=%s removed=%s kept_real=%s after=%s fake_remaining=%s official %s -> %s"
        % (
            stats.get("heuristic_before"), stats.get("would_remove"), stats.get("removed"),
            stats.get("kept_real"), stats.get("heuristic_after"), stats.get("fake_remaining"),
            stats.get("official_before"), stats.get("official_after"),
        )
    )
    for label in ("protected_before", "protected_after"):
        block = stats.get(label) or {}
        for sid, rows in block.items():
            print(label, sid, json.dumps(rows, ensure_ascii=False))


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="WayneBot data hygiene")
    parser.add_argument("--db", default=os.getenv("WAYNE_DB_PATH") or "data/wayne_market.db")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    apply = bool(args.apply)
    if not quick_check_ok(args.db):
        print("quick_check failed; abort")
        return 2
    pct = clean_dirty_pct_change(args.db, apply=apply)
    _print_pct(pct)
    heur = clean_fake_heuristic_gaps(args.db, apply=apply)
    _print_heuristic(heur)
    corrupt = cleanup_old_corrupt_dbs(args.db, apply=apply, min_age_days=7, quick_check_passed=True)
    print("corrupt", json.dumps({k: corrupt.get(k) for k in ("kept", "kept_mb", "deleted", "reclaim_mb", "apply")}, ensure_ascii=False))
    if apply:
        wal = checkpoint_wal(args.db)
        print("wal", json.dumps(wal, ensure_ascii=False))
        pct2 = clean_dirty_pct_change(args.db, apply=True)
        heur2 = clean_fake_heuristic_gaps(args.db, apply=True)
        print("pct second updated", pct2.get("updated"), "remaining", pct2.get("dirty_remaining"))
        print("heuristic second removed", heur2.get("removed"), "fake_remaining", heur2.get("fake_remaining"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
