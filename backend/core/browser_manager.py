"""Shared Chromium process, bounded page count, ordinary Playwright rendering."""

from __future__ import annotations

import asyncio
from pathlib import Path
from backend.config import get_settings
from backend.logging_setup import get_logger
from backend.core.network import browser_proxy
from backend.core.http_client import get_chromium_executable

logger = get_logger()


class BrowserManager:
    def __init__(self):
        self._lock = asyncio.Lock()
        self._browser = None
        self._playwright = None
        self._semaphore = None

    @property
    def available(self):
        return self._browser is not None and self._browser.is_connected()

    async def start(self):
        async with self._lock:
            if self.available:
                return True
            try:
                from playwright.async_api import async_playwright

                if self._playwright is None:
                    self._playwright = await async_playwright().start()
                launcher = self._playwright.chromium
                path = get_chromium_executable() or launcher.executable_path
                if not Path(path).is_file():
                    raise FileNotFoundError("Chromium 未安装")
                self._browser = await launcher.launch(
                    headless=True, executable_path=path, timeout=25000
                )
                self._semaphore = asyncio.Semaphore(
                    max(1, get_settings().playwright_concurrency)
                )
                logger.info("Chromium 已启动，APKCombo 使用浏览器加载")
                return True
            except Exception as exc:
                logger.warning("Chromium 启动失败 {}", str(exc)[:160])
                if self._playwright:
                    await self._playwright.stop()
                self._playwright = None
                self._browser = None
                return False

    async def new_page(self, url):
        if not await self.start():
            raise RuntimeError("Chromium 未能启动，请检查 chromium 目录")
        sem = self._semaphore
        await sem.acquire()
        try:
            # Browser.new_page owns a new context. Closing it also closes the
            # context. Proxy changes are applied to the next navigation.
            page = await self._browser.new_page(
                proxy=browser_proxy(url), accept_downloads=False
            )
            return page, sem
        except BaseException:
            sem.release()
            raise

    async def close_page(self, page, semaphore):
        try:
            await page.close()
        finally:
            semaphore.release()

    async def stop(self):
        async with self._lock:
            try:
                if self._browser:
                    await self._browser.close()
            finally:
                self._browser = None
                if self._playwright:
                    await self._playwright.stop()
                self._playwright = None


_browser_manager = None


def get_browser_manager():
    global _browser_manager
    if _browser_manager is None:
        _browser_manager = BrowserManager()
    return _browser_manager
