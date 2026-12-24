"""One authenticated loopback Chrome session, one active job per host."""

import asyncio
import contextvars
import re
import secrets
import time
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect

from backend.config import get_settings

router = APIRouter()
workers = {}
finished = {}
automatic = contextvars.ContextVar("automatic", default=False)
last_batch = 0.0
batch_lock = asyncio.Lock()


async def pace_batch():
    global last_batch
    async with batch_lock:
        await asyncio.sleep(
            max(0, last_batch + get_settings().batch_gap - time.monotonic())
        )
        last_batch = time.monotonic()


priority = contextvars.ContextVar("priority", default=0)
session = None
queue = {}
paused = {}
paired = Path("data/chrome.key")


def allowed(url):
    u = urlsplit(url)
    return u.scheme == "https" and u.netloc in ("apkpure.net", "apkcombo.com")


def status():
    return dict(
        connected=session is not None,
        paired=paired.exists(),
        pending=len(queue),
        waiting=sum(not j["sent"] for j in queue.values()),
        remaining={
            h: int(v - time.monotonic()) + 1
            for h, v in paused.items()
            if v > time.monotonic()
        },
        paused=[k for k, v in paused.items() if time.monotonic() < v],
    )


@router.post("/api/chrome/pair")
async def pair(request: Request):
    if (
        request.headers.get("origin")
        not in ("http://127.0.0.1:8000", "http://localhost:8000")
        or request.headers.get("host") not in ("127.0.0.1:8000", "localhost:8000")
        or request.headers.get("x-local-pair") != "1"
    ):
        raise HTTPException(403)
    paired.parent.mkdir(exist_ok=True)
    if not paired.exists():
        with paired.open("x") as f:
            f.write(secrets.token_hex(24))
    from fastapi.responses import JSONResponse

    return JSONResponse(
        {"key": paired.read_text().strip()}, headers={"Cache-Control": "no-store"}
    )


async def pump(host):
    # A worker sleeps per host, never holding the other host or a global lock.
    try:
        while session is not None:
            candidates = [
                (k, j)
                for k, j in queue.items()
                if j["host"] == host and not j["future"].done()
            ]
            if not candidates:
                return
            key, j = min(candidates, key=lambda pair: pair[1]["rank"])
            cfg = get_settings()
            now = time.monotonic()
            if paused.get(host, 0) > now:
                for _, item in candidates:
                    item["future"].set_exception(
                        PermissionError("访问受限，暂停该站点")
                    )
                return
            gap = max(
                cfg.page_gap,
                cfg.detail_gap if j["kind"] == "detail" and j["rank"] == 4 else 0,
            )
            remaining = finished.get(host, -10000) + gap - now
            if remaining > 0:
                await asyncio.sleep(min(remaining, 0.5))
                continue
            j["sent"] = True
            future = j["future"]
            try:
                await asyncio.wait_for(
                    session.send_json(dict(id=key, url=j["url"], kind=j["kind"])), 5
                )
                # Only count transport time after dispatch. The extension has a 30 s page budget.
                await asyncio.wait_for(asyncio.shield(future), 45)
            except Exception as e:
                if not future.done():
                    future.set_exception(e)
            finally:
                finished[host] = time.monotonic()
    finally:
        workers.pop(host, None)


async def load(url, kind, rank=None):
    if not allowed(url):
        raise ValueError("不支持的站点")
    if session is None:
        raise ConnectionError("Chrome 扩展未连接")
    host = urlsplit(url).hostname
    if paused.get(host, 0) > time.monotonic():
        raise PermissionError("访问受限，暂停该站点")
    rank = priority.get() if rank is None else rank
    for job in queue.values():
        if job["url"] == url and job["kind"] == kind and not job["future"].done():
            job["rank"] = min(rank, job["rank"])
            future = job["future"]
            break
    else:
        key = secrets.token_hex(12)
        future = asyncio.get_running_loop().create_future()
        queue[key] = dict(
            url=url, kind=kind, host=host, sent=False, rank=rank, future=future
        )

        def cleanup(f):
            queue.pop(key, None)
            if not f.cancelled():
                f.exception()

        future.add_done_callback(cleanup)
        if host not in workers:
            workers[host] = asyncio.create_task(pump(host))
    return await asyncio.shield(future)


@router.websocket("/api/chrome/socket")
async def socket(ws: WebSocket):
    if (
        not re.fullmatch("chrome-extension://[a-p]{32}", ws.headers.get("origin", ""))
        or not paired.exists()
    ):
        return await ws.close(code=1008)
    global session
    await ws.accept()
    try:
        token = await asyncio.wait_for(ws.receive_text(), 5)
        if session or not secrets.compare_digest(
            token.encode(), paired.read_bytes().strip()
        ):
            return await ws.close(code=1008)
        session = ws
        await ws.send_json({"ready": True})

        if get_settings().auto_collect:
            from backend.cron.update_tracker import auto_update

            asyncio.create_task(
                auto_update(
                    sources=[
                        "apkpure",
                        "apkpure_intl",
                        "apkcombo",
                        "apkcombo_new",
                        "apkcombo_trending",
                    ]
                )
            )
        while True:
            msg = await asyncio.wait_for(ws.receive_json(), 55)
            if msg.get("ping"):
                await ws.send_json({"pong": True})
                continue
            job = queue.get(msg.get("id"))
            if not job or not job["sent"] or job["future"].done():
                continue
            f = job["future"]
            url = msg.get("url", "")
            err = msg.get("error")
            if err == "blocked":
                paused[job["host"]] = (
                    time.monotonic() + 60 * get_settings().cooldown_minutes
                )
                f.set_exception(
                    PermissionError(
                        f"访问受限，暂停 {get_settings().cooldown_minutes} 分钟"
                    )
                )
            elif err == "timeout":
                f.set_exception(TimeoutError("页面加载超时"))
            elif (
                err
                or not allowed(url)
                or urlsplit(url).hostname != job["host"]
                or not msg.get("html")
            ):
                f.set_exception(ValueError("未识别页面或页面跳转异常"))
            else:
                f.set_result((url, msg["html"]))
    except (WebSocketDisconnect, TimeoutError, ValueError, RuntimeError):
        pass
    finally:
        if session is ws:
            session = None
            for job in queue.values():
                if not job["future"].done():
                    job["future"].set_exception(ConnectionError("Chrome 扩展已断开"))
