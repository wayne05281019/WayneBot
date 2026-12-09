#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本機量測每顆主鍵／查股子鍵按下後到每則回覆的秒數，並存下文字與圖檔供前後對照。

不連 Telegram：假 Update／假 bot 接住所有 send/reply/edit，記時間與內容。
用法：WAYNE_SKIP_POLLING=1 python3 scripts/bench_buttons.py --db /tmp/x.db --out /tmp/bench_A [--only 名稱,...]
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import hashlib
import json
import os
import sys
import time
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

UID = 9001
# 量測絕不可碰真 Telegram：拔掉 token、白名單只留假 uid
for _k in ("TELEGRAM_BOT_TOKEN", "WAYNE_FAMILY_CHAT_IDS"):
    os.environ.pop(_k, None)
os.environ["TELEGRAM_CHAT_ID"] = str(UID)
os.environ["WAYNE_SKIP_POLLING"] = "1"
os.environ["WAYNE_SCREEN_NOTIFY"] = "0"


class Recorder:
    def __init__(self, out_dir: str):
        self.out_dir = out_dir
        self.t0 = time.monotonic()
        self.events: list[dict] = []
        self._mid = 1000

    def reset(self):
        self.t0 = time.monotonic()
        self.events = []

    def _payload(self, obj):
        if obj is None:
            return None
        if isinstance(obj, (bytes, bytearray)):
            return bytes(obj)
        if isinstance(obj, str):
            if os.path.isfile(obj):
                with open(obj, "rb") as fh:
                    return fh.read()
            return None
        for attr in ("input_file_content",):
            v = getattr(obj, attr, None)
            if isinstance(v, (bytes, bytearray)):
                return bytes(v)
        media = getattr(obj, "media", None)
        if media is not None and media is not obj:
            return self._payload(media)
        if hasattr(obj, "read"):
            try:
                pos = obj.tell()
            except Exception:
                pos = None
            data = obj.read()
            try:
                if pos is not None:
                    obj.seek(pos)
            except Exception:
                pass
            return data if isinstance(data, (bytes, bytearray)) else None
        return None

    def _save_img(self, data: bytes) -> str:
        h = hashlib.sha1(data).hexdigest()[:12]
        p = os.path.join(self.out_dir, "img", f"{h}.png")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        if not os.path.isfile(p):
            with open(p, "wb") as fh:
                fh.write(data)
        return h

    def fake_msg(self, text: str = ""):
        self._mid += 1
        return FakeMessage(self, text=text, mid=self._mid)

    def log(self, method: str, args, kwargs):
        ev = {"t": round(time.monotonic() - self.t0, 3), "m": method}
        txt = kwargs.get("text") or kwargs.get("caption")
        if txt is None:
            for a in args:
                if isinstance(a, str) and not os.path.isfile(a):
                    txt = a
                    break
        if txt is not None:
            ev["text"] = str(txt)
        imgs = []
        for key in ("photo", "document"):
            if key in kwargs:
                d = self._payload(kwargs[key])
                if d:
                    imgs.append(self._save_img(d))
        if "media" in kwargs and isinstance(kwargs["media"], (list, tuple)):
            for m in kwargs["media"]:
                d = self._payload(m)
                if d:
                    imgs.append(self._save_img(d))
                cap = getattr(m, "caption", None)
                if cap:
                    ev.setdefault("caps", []).append(str(cap))
        for a in args:
            if isinstance(a, (list, tuple)):
                for m in a:
                    d = self._payload(m)
                    if d:
                        imgs.append(self._save_img(d))
            elif not isinstance(a, (str, int)):
                d = self._payload(a)
                if d:
                    imgs.append(self._save_img(d))
            elif isinstance(a, str) and os.path.isfile(a):
                d = self._payload(a)
                if d:
                    imgs.append(self._save_img(d))
        if imgs:
            ev["imgs"] = imgs
        rm = kwargs.get("reply_markup")
        kb = _kb_dump(rm)
        if kb:
            ev["kb"] = kb
        self.events.append(ev)


def _kb_dump(rm):
    if rm is None:
        return None
    rows = getattr(rm, "inline_keyboard", None) or getattr(rm, "keyboard", None)
    if not rows:
        return None
    out = []
    for r in rows:
        out.append([str(getattr(b, "text", b)) for b in r])
    return out


class _Async:
    def __init__(self, rec: Recorder, name: str, owner=None):
        self.rec, self.name, self.owner = rec, name, owner

    async def __call__(self, *args, **kwargs):
        self.rec.log(self.name, args, kwargs)
        if self.name.endswith("media_group"):
            n = len(kwargs.get("media") or (args[0] if args else []) or [])
            return [self.rec.fake_msg() for _ in range(max(1, n))]
        if self.name in ("delete", "delete_message", "answer", "send_chat_action", "pin", "unpin"):
            return True
        return self.rec.fake_msg(str(kwargs.get("text") or ""))


class FakeMessage:
    def __init__(self, rec: Recorder, text: str = "", mid: int = 1):
        self._rec = rec
        self.text = text
        self.caption = None
        self.message_id = mid
        self.chat_id = UID
        self.chat = SimpleNamespace(id=UID, type="private")
        self.from_user = SimpleNamespace(id=UID, first_name="bench", is_bot=False)
        self.date = dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=5)
        self.photo = None
        self.reply_markup = None

    def __getattr__(self, name):
        if name.startswith(("reply_", "edit_", "delete", "pin", "unpin", "copy", "forward")):
            return _Async(self._rec, name, self)
        raise AttributeError(name)


class FakeBot:
    def __init__(self, rec: Recorder):
        self._rec = rec
        self.id = 1
        self.username = "bench_bot"

    def __getattr__(self, name):
        return _Async(self._rec, name)


def make_update(rec: Recorder, *, text: str = "", data: str = ""):
    msg = rec.fake_msg(text)
    user = msg.from_user
    if data:
        q = SimpleNamespace(
            id="cb", data=data, from_user=user, message=msg,
            answer=_Async(rec, "answer"),
            edit_message_text=_Async(rec, "edit_message_text"),
            edit_message_reply_markup=_Async(rec, "edit_message_reply_markup"),
            edit_message_caption=_Async(rec, "edit_message_caption"),
            edit_message_media=_Async(rec, "edit_message_media"),
            delete_message=_Async(rec, "delete_message"),
        )
        return SimpleNamespace(
            callback_query=q, message=None, effective_user=user,
            effective_message=msg, effective_chat=msg.chat, update_id=1,
        )
    return SimpleNamespace(
        callback_query=None, message=msg, effective_user=user,
        effective_message=msg, effective_chat=msg.chat, update_id=1,
    )


CASES = [
    # (名稱, 種類, 值)
    ("查股2330", "text", "2330"),
    ("查股7717", "text", "7717"),
    ("情境預估", "cb", "sf:2330"),
    ("出場雙情勢", "cb", "ed:2330"),
    ("連動族群", "cb", "rel:2330"),
    ("介紹圖", "cb", "i:2330"),
    ("產業", "cb", "n:2330"),
    ("籌碼", "cb", "h:2330"),
    ("價值", "cb", "f:2330"),
    ("高低導航圖", "cb", "g:2330"),
    ("台股大盤", "text", "台股大盤"),
    ("看波浪位階", "cb", "ws:open"),
    ("波浪位階", "text", "波浪位階"),
    ("勝率買點", "text", "勝率買點"),
    ("海選", "text", "海選"),
    ("持股", "text", "持股"),
    ("加入觀察", "text", "加入觀察"),
    ("資金輪動", "text", "資金輪動"),
    ("沖區", "text", "沖區"),
    ("壓撐觀察", "text", "壓撐觀察"),
    ("低估名單", "text", "低估名單"),
    ("連買區", "text", "連買區"),
    ("剛脫離零", "text", "剛脫離零"),
    ("洞燭先機", "text", "洞燭先機"),
    ("綜合篩選", "text", "綜合篩選"),
    ("飆大", "text", "飆大"),
]


async def _drain(timeout: float):
    me = asyncio.current_task()
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        pend = [t for t in asyncio.all_tasks() if t is not me and not t.done()]
        if not pend:
            return True
        await asyncio.wait(pend, timeout=min(2.0, max(0.1, end - time.monotonic())))
    return False


async def run(db: str, out: str, only: set[str] | None, timeout: float, repeat: int = 1):
    from bot_servers import WayneTelegramBot

    os.makedirs(out, exist_ok=True)
    rec = Recorder(out)
    bot = WayneTelegramBot(token="0:bench", chat_id=str(UID), db_path=db)
    ctx = SimpleNamespace(bot=FakeBot(rec), user_data={}, chat_data={}, bot_data={}, args=[])
    results = {}
    plan = [
        (name if r == 0 else f"{name}#{r + 1}", kind, val)
        for name, kind, val in CASES
        if not only or name in only
        for r in range(max(1, repeat))
    ]
    for name, kind, val in plan:
        rec.reset()
        upd = make_update(rec, text=val if kind == "text" else "", data=val if kind == "cb" else "")
        t0 = time.monotonic()
        err = ""
        try:
            if kind == "text":
                await asyncio.wait_for(bot.on_text(upd, ctx), timeout)
            else:
                await asyncio.wait_for(bot.on_callback(upd, ctx), timeout)
            done = await _drain(timeout)
            if not done:
                err = "drain-timeout"
        except Exception as exc:  # noqa: BLE001
            err = f"{type(exc).__name__}: {exc}"
        total = time.monotonic() - t0
        evs = [e for e in rec.events if e["m"] not in ("answer", "send_chat_action")]
        content = [e for e in evs if e.get("imgs") or (e.get("text") and len(e["text"]) > 40)]
        results[name] = {
            "total": round(total, 2),
            "first": evs[0]["t"] if evs else None,
            "first_content": content[0]["t"] if content else None,
            "last_content": content[-1]["t"] if content else None,
            "n_events": len(evs),
            "n_imgs": sum(len(e.get("imgs") or []) for e in evs),
            "err": err,
            "events": evs,
        }
        print(
            f"{name:8s} total={total:6.2f}s first={results[name]['first']} "
            f"content={results[name]['first_content']}→{results[name]['last_content']} "
            f"imgs={results[name]['n_imgs']} {err}",
            flush=True,
        )
    with open(os.path.join(out, "results.json"), "w", encoding="utf-8") as fh:
        json.dump(results, fh, ensure_ascii=False, indent=1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--only", default="")
    ap.add_argument("--timeout", type=float, default=240.0)
    ap.add_argument("--repeat", type=int, default=1, help="同一程序連按 N 次（第 2 次＝常駐熱態）")
    a = ap.parse_args()
    only = {s for s in a.only.split(",") if s} or None
    asyncio.run(run(a.db, a.out, only, a.timeout, a.repeat))


if __name__ == "__main__":
    main()
