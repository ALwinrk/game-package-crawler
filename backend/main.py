"""FastAPI 主应用 — 入口、生命周期、中间件 + 快速启动/关闭 (v3.0)."""

from __future__ import annotations

import asyncio
import ctypes
import os
import signal
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from backend import news
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.util import get_remote_address
from slowapi.errors import RateLimitExceeded

from backend.api.routes import router
from backend import hot, hot_api, hot_sync
from backend.config import get_settings
from backend.core.network import display
from backend.db.database import init_db, close_db
from backend.download.manager import get_download_manager
from backend.logging_setup import setup_logging, get_logger


# ── 浏览器就绪事件 (v3.0: 后台初始化, 不阻塞服务启动) ────
browser_ready = asyncio.Event()
browser_failed = asyncio.Event()  # v3.6: 浏览器初始化失败标志


# ── 强制退出 (v3.0: 秒级关闭) ──────────────────────────

_force_exit = False

def _do_force_exit():
    global _force_exit
    if _force_exit:
        return
    _force_exit = True
    try:
        print("[v3.0] 收到退出信号，强制关闭...")
        loop = asyncio.get_running_loop()
        tasks = [t for t in asyncio.all_tasks(loop) if t is not asyncio.current_task()]
        for task in tasks:
            task.cancel()
    except Exception:
        pass
    os._exit(0)


def setup_console_handler():
    """注册 Windows 控制台关闭事件 + Unix 信号处理."""
    if sys.platform == "win32":
        @ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_uint)
        def _handler(ctrl_type):
            if ctrl_type == 2:  # CTRL_CLOSE_EVENT
                _do_force_exit()
                return True
            return False
        ctypes.windll.kernel32.SetConsoleCtrlHandler(_handler, True)
    else:
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda s, f: _do_force_exit())


# ── 生命周期 ────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    """FastAPI 生命周期管理 (v3.0: 后台初始化 + 快速关闭)."""
    # 启动
    settings = get_settings()
    setup_logging(
        log_dir="./logs",
        level=settings.log_level,
        retention=settings.log_retention_days,
    )
    logger = get_logger()
    logger.info("=" * 60)
    logger.info("游戏包名爬虫系统 v4.6.1 启动中...")
    logger.info("=" * 60)

    # 数据库 (同步, 极快)
    init_db()
    logger.info("SQLite 数据库已初始化: data/crawler.db")

    # 下载管理器
    download_mgr = get_download_manager()
    from backend.api.websocket import get_ws_manager
    ws_mgr = get_ws_manager()

    async def on_download_progress(task):
        await ws_mgr.send_download_progress(task.to_dict())

    download_mgr.on_progress(on_download_progress)
    download_task = asyncio.create_task(download_mgr.start())
    logger.info("下载管理器已启动 (并发={})", settings.download_concurrency)

    # 浏览器管理器 — v3.0.1: 保存句柄以便关闭时取消
    async def _init_browser_background():
        try:
            from backend.core.browser_manager import get_browser_manager
            mgr = get_browser_manager()
            if not await mgr.start():
                raise RuntimeError("Chromium 初始化失败")
            browser_ready.set()
            logger.info("Playwright 浏览器就绪")
        except asyncio.CancelledError:
            raise  # 重新抛出, 让外层 asyncio.gather(return_exceptions=True) 处理
        except Exception as e:
            logger.warning("浏览器初始化失败 (慢速源不可用): {}", e)
            browser_failed.set()
            browser_ready.set()   # v3.6: 仍标记就绪，避免前端无限等待

    browser_task = asyncio.create_task(_init_browser_background())

    # ── 每日更新面板后台任务 (v3.2: 启动时检查缓存, 避免新安装空白) ──

    # 检查数据库是否已有实时面板数据
    from backend.db.database import get_connection
    from backend.cron.update_tracker import run_periodic_updates, get_last_modified

    has_data = False
    conn = get_connection()
    try:
        count = conn.execute("SELECT COUNT(*) FROM daily_updates").fetchone()[0]
        has_data = count > 0
    finally:
        conn.close()

    update_task = asyncio.create_task(run_periodic_updates())

    if has_data:
        logger.info("已有缓存数据 ({} 条), 面板立即可用", count)
    else:
        logger.info("无缓存，启动首次采集")

    logger.info("当前网络 {}", display("https://apkpure.net/"))
    logger.info("启用站点: {}", ", ".join(settings.enabled_sites))
    logger.info("服务就绪 — 前端可访问 http://127.0.0.1:8000")

    await asyncio.to_thread(hot.init)
    await asyncio.to_thread(hot_api.queue.init)
    migration=asyncio.create_task(asyncio.to_thread(artwork.migrate))
    monitors = [asyncio.create_task(fn()) for fn in (hot_sync.sync_loop,hot_api.monitor,news.monitor)]
    yield
    await migration
    if hot_api._task:monitors.append(hot_api._task)
    for task in monitors:
        task.cancel()
    await asyncio.gather(*monitors,return_exceptions=True)

    # 关闭 — v3.0.1: 取消所有后台任务
    logger.info("正在关闭...")
    download_task.cancel()
    browser_task.cancel()
    update_task.cancel()
    try:
        await asyncio.wait_for(download_mgr.stop(), timeout=1.5)
    except asyncio.TimeoutError:
        pass
    await asyncio.gather(browser_task, update_task, return_exceptions=True)
    from backend.core.browser_manager import get_browser_manager
    await get_browser_manager().stop()
    close_db()
    logger.info("系统已关闭")


# ── FastAPI 应用 ────────────────────────────────────────

app = FastAPI(
    title="游戏包名爬虫系统",
    description="Android APK 版本排查工具 — 后端 API",
    version="4.6.1",
    lifespan=lifespan,
)

# 速率限制 (v3.0.1)
limiter = Limiter(key_func=get_remote_address, default_limits=["60/minute"])
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://127.0.0.1:8000",
        "http://localhost:8000",
        "http://127.0.0.1:5173",
        "http://localhost:5173",
    ],
    allow_credentials=False,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)

from backend.core import bridge
app.include_router(bridge.router)
from backend import artwork
app.include_router(artwork.router)
app.include_router(hot_api.router)
app.include_router(news.router)
app.include_router(router)


# ── 健康检查 (v3.0) ─────────────────────────────────────

@app.get("/api/ready")
async def ready():
    if browser_failed.is_set():
        return {"status": "ready", "browser_available": False}
    if not browser_ready.is_set():
        return {"status": "loading"}
    return {"status": "ready", "browser_available": True}


# ── 静态文件 (Vue3 前端) ─────────────────────────────────

FRONTEND_DIST = Path(__file__).parent.parent / "frontend" / "dist"

if (FRONTEND_DIST / "assets").is_dir():
    app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")

    @app.get("/icons.js")
    async def icon_worker():
        return FileResponse(FRONTEND_DIST / "icons.js",media_type="application/javascript",headers={"Cache-Control":"no-cache"})

    @app.get("/")
    @app.get("/{full_path:path}")
    async def serve_spa(full_path: str = ""):
        if full_path.startswith("api/") or full_path.startswith("ws"):
            from fastapi.responses import JSONResponse
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        index_path = FRONTEND_DIST / "index.html"
        if index_path.exists():
            return FileResponse(index_path)
        return {"message": "Frontend not built. Run: cd frontend && npm run build"}

    get_logger().info("前端静态文件已挂载: {}", FRONTEND_DIST)


# ── 直接启动入口 ─────────────────────────────────────────

if __name__ == "__main__":
    import uvicorn

    # v3.8: 确保工作目录为项目根 (与 launcher.py 行为一致)
    project_root = Path(__file__).parent.parent
    os.chdir(project_root)

    setup_console_handler()
    uvicorn.run(
        "backend.main:app",
        host="127.0.0.1",
        port=8000,
        timeout_graceful_shutdown=2,
        log_level="info",
    )
