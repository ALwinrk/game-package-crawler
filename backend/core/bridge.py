"""One authenticated loopback Chrome session, one active job per host."""

import asyncio
import contextvars
import re
import secrets
import time
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect

router = APIRouter()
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


async def dispatch():
    if session is None:
        return
    busy = {j["host"] for j in queue.values() if j["sent"]}
    for key, j in sorted(list(queue.items()), key=lambda x: x[1]["rank"]):
        if j["sent"] or j["host"] in busy or j["future"].done():
            continue
        if paused.get(j["host"], 0) > time.monotonic():
            j["future"].set_exception(PermissionError("访问受限，暂停该站点"))
            continue
        busy.add(j["host"])
        j["sent"] = True
        await session.send_json(dict(id=key, url=j["url"], kind=j["kind"]))


async def load(url, kind, rank=None):
    if not allowed(url):
        raise ValueError("不支持的站点")
    if session is None:
        raise ConnectionError("Chrome 扩展未连接")
    key = secrets.token_hex(12)
    future = asyncio.get_running_loop().create_future()
    queue[key] = dict(
        url=url,
        kind=kind,
        host=urlsplit(url).hostname,
        sent=False,
        rank=priority.get() if rank is None else rank,
        future=future,
    )
    try:
        await dispatch()
        return await asyncio.wait_for(future, 120)
    finally:
        queue.pop(key, None)
        await dispatch()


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
        from backend.cron.update_tracker import update_once

        asyncio.create_task(
            update_once(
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
                paused[job["host"]] = time.monotonic() + 600
                f.set_exception(PermissionError("访问受限，检查 Chrome 后等待 10 分钟"))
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
