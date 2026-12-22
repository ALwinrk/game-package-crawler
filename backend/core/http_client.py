"""HTTP 请求与动态渲染共用系统代理配置。"""

from __future__ import annotations

import asyncio
import os
import queue
import sys
import threading
from urllib.parse import urlparse

from backend.config import get_settings
from backend.core.network import proxy_for, browser_proxy
from backend.logging_setup import get_logger

logger = get_logger()


# ── Chromium 定位 ──────────────────────────────────────────

def get_chromium_executable() -> str | None:
    """定位 Chromium 浏览器可执行文件.

    优先级:
    1. 环境变量 _CHROMIUM_DIR 指定的路径
    2. PyInstaller EXE 打包后 — 优先 EXE 同目录/chromium/（持久, v3.3）
    3. PyInstaller EXE 打包后 — 回退 sys._MEIPASS/chromium/（临时）
    4. 开发模式 — 在 LOCALAPPDATA/ms-playwright/ 下找

    Returns:
        chrome-headless-shell.exe 或 chrome.exe 的路径, 找不到返回 None.
    """
    candidates: list[str] = []

    # 环境变量优先
    env_dir = os.environ.get("_CHROMIUM_DIR", "")
    if env_dir:
        for name in ("chrome-headless-shell.exe", "chrome.exe"):
            p = os.path.join(env_dir, name)
            if os.path.isfile(p):
                return p

    if getattr(sys, "frozen", False):
        # v3.3: 优先从 EXE 同目录的持久 chromium/ 查找
        exe_dir = os.path.dirname(sys.executable)
        persistent_chromium = os.path.join(exe_dir, "chromium")
        if os.path.isdir(persistent_chromium):
            for name in ("chrome-headless-shell.exe", "chrome.exe"):
                p = os.path.join(persistent_chromium, name)
                if os.path.isfile(p):
                    return p
        # 回退到 PyInstaller 临时解压目录
        temp_chromium = os.path.join(sys._MEIPASS, "chromium")  # type: ignore[attr-defined]
        for name in ("chrome-headless-shell.exe", "chrome.exe"):
            p = os.path.join(temp_chromium, name)
            if os.path.isfile(p):
                return p
        # v3.4: 回退到服务器安装的 Playwright Chromium (LOCALAPPDATA/ms-playwright)

    # 通用路径: ms-playwright (开发模式 + EXE 最终兜底)
    local_appdata = os.environ.get("LOCALAPPDATA", "")
    ms_dir = os.path.join(local_appdata, "ms-playwright")
    if os.path.isdir(ms_dir):
        for root, dirs, files in os.walk(ms_dir):
            depth = root.replace(ms_dir, "").count(os.sep)
            if depth > 2:
                continue
            for f in files:
                if f in ("chrome-headless-shell.exe", "chrome.exe"):
                    return os.path.join(root, f)
    return None

# ── Cloudflare 检测 ────────────────────────────────────────

_CF_SIGNATURES: list[str] = [
    "cf-browser-verify",
    "Cloudflare",
    "Attention Required",
    "cf-challenge",
    "cf_captcha",
    "cf-wrapper",
    "Checking your browser",
    "DDoS protection",
    "Just a moment",
]


def is_cloudflare_block(html: str) -> bool:
    """检测是否为 Cloudflare JS 挑战页面."""
    if len(html) > 20000:
        return False
    html_lower = html.lower()
    return any(sig.lower() in html_lower for sig in _CF_SIGNATURES)


# ── 代理 ────────────────────────────────────────────────────

# ── URL 安全验证 (SSRF 防护) ─────────────────────────────

import ipaddress as _ipaddress

# 已知的 APK 源域名白名单
_ALLOWED_DOMAINS: set[str] = {
    "apkpure.com", "apkpure.net",
    "apkcombo.com", "apkcombo.org",
    "apkmirror.com",
    "apkvision.org",
    "play.google.com", "android.googleapis.com",
    "google.com", "googleapis.com",
}


def validate_url(url: str, allow_all_https: bool = False) -> str:
    """验证 URL 安全性，防止 SSRF。

    规则:
        1. 必须 http:// 或 https://
        2. 拒绝解析到私有/回环/链路本地 IP 的域名
        3. 若 allow_all_https=False (默认), 域名必须在白名单中
        4. 若 allow_all_https=True, 允许任意 HTTPS URL (仅拒绝私有IP)

    Returns:
        规范化后的 URL。

    Raises:
        ValueError: URL 不安全。
    """
    import socket as _socket

    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"不支持的协议: {parsed.scheme}")

    hostname = parsed.hostname
    if not hostname:
        raise ValueError("无效 URL: 缺少主机名")

    # 拒绝原始 IP 地址 (数字格式)
    ip = None
    try:
        ip = _ipaddress.ip_address(hostname)
    except ValueError:
        pass  # 不是 IP 地址，DNS 检查下面做
    if ip is not None:
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast:
            raise ValueError(f"拒绝内部 IP: {hostname}")
        if ip.version == 4 and (ip.is_reserved or ip.is_unspecified):
            raise ValueError(f"拒绝保留 IP: {hostname}")

    # DNS 解析后检查 (防 DNS rebinding)
    try:
        resolved = _socket.getaddrinfo(hostname, None, _socket.AF_INET)
        seen_ips: set[str] = set()
        for family, _type, _proto, _cname, sockaddr in resolved:
            ip_addr = sockaddr[0]  # IP 在 sockaddr 元组第一个元素
            if ip_addr in seen_ips:
                continue
            seen_ips.add(ip_addr)
            try:
                ip = _ipaddress.ip_address(ip_addr)
                if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast:
                    raise ValueError(f"域名 {hostname} 解析到内部 IP: {ip_addr}")
                if ip.version == 4 and (ip.is_reserved or ip.is_unspecified):
                    raise ValueError(f"域名 {hostname} 解析到保留 IP: {ip_addr}")
            except ValueError as ip_err:
                if "解析到" in str(ip_err):  # 我们的内部 IP 错误
                    raise
                # 其他 ValueError (如非标准 IP 格式) 忽略
    except _socket.gaierror:
        raise ValueError(f"域名解析失败: {hostname}")

    # 域名白名单检查
    if not allow_all_https:
        allowed = False
        for domain in _ALLOWED_DOMAINS:
            if hostname == domain or hostname.endswith("." + domain):
                allowed = True
                break
        if not allowed:
            raise ValueError(f"域名不在白名单中: {hostname} 如需访问，使用 allow_all_https=True")

    return parsed.geturl()


def _http_get_sync(url: str) -> tuple[int, str]:
    """Use the configured route and let the search orchestrator handle retries."""
    from curl_cffi import requests
    try:
        response = requests.get(url,proxy=proxy_for(url),timeout=max(5,get_settings().request_timeout),
                                headers={"Accept":"text/html,application/xhtml+xml","Accept-Language":"zh-CN,zh;q=0.9,en;q=0.7"})
        if response.status_code in (403,429):
            return response.status_code, ""
        if is_cloudflare_block(response.text):
            return 403, ""
        return response.status_code,response.text
    except requests.exceptions.Timeout:
        return 0,"连接超时，请检查系统代理和网络"
    except requests.exceptions.RequestException as exc:
        return 0,f"网络连接失败 curl {exc.code}"


async def http_get(url: str) -> tuple[int, str]:
    """异步 HTTP GET."""
    return await asyncio.to_thread(_http_get_sync, url)


# ── StealthySession 后端 ────────────────────────────────────

# CF 求解器最大递归次数 (v3.5: 防止 interactive Turnstile 无限循环)
_MAX_CF_SOLVE_ATTEMPTS = 2


def _stealth_get_sync(url: str) -> tuple[int, str]:
    """同步浏览器 GET — StealthySession (Chromium + CF 绕过).

    v3.5: 使用 _StealthySessionWithLimit 子类限制 CF 求解递归次数,
    防止 APKPure interactive Turnstile 无限循环导致线程卡死 75s.
    """
    from scrapling.fetchers import StealthySession

    # v3.5: StealthySession 子类 — CF 求解递归限制
    class _StealthySessionWithLimit(StealthySession):
        _cf_attempts: int = 0

        def _cloudflare_solver(self, page) -> None:
            self._cf_attempts += 1
            if self._cf_attempts > _MAX_CF_SOLVE_ATTEMPTS:
                logger.warning(
                    "CF solve aborted after {} attempts for {} (interactive challenge unsolvable)",
                    _MAX_CF_SOLVE_ATTEMPTS, urlparse(url).hostname,
                )
                return None
            return super()._cloudflare_solver(page)

    settings = get_settings()
    proxy_config = browser_proxy(url)

    hard_timeout = settings.stealth_timeout + 30.0
    result_queue: queue.Queue = queue.Queue()

    chrome_exe = get_chromium_executable()

    def _worker():
        try:
            with _StealthySessionWithLimit(
                headless=True,
                solve_cloudflare=True,
                block_ads=True,
                disable_resources=True,
                timeout=int((settings.stealth_timeout + 15) * 1000),
                google_search=False,
                proxy=proxy_config,
                executable_path=chrome_exe,
            ) as s:
                resp = s.fetch(url, headers={"Accept-Language": "zh-CN,zh;q=0.9"})
                if resp.status == 200 and len(resp.html_content) > 500:
                    if is_cloudflare_block(resp.html_content):
                        result_queue.put((0, f"CF bypass failed: {urlparse(url).hostname}"))
                    else:
                        result_queue.put((resp.status, resp.html_content))
                else:
                    result_queue.put((resp.status, resp.html_content or ""))
        except Exception as e:
            result_queue.put((0, f"{type(e).__name__}: {e!s}"[:80]))

    worker = threading.Thread(target=_worker, daemon=True)
    worker.start()
    worker.join(timeout=hard_timeout)

    if worker.is_alive():
        logger.warning("StealthySession timeout after {:.0f}s for {}", hard_timeout, url[:60])
        return 0, f"StealthySession timeout after {hard_timeout:.0f}s"

    try:
        return result_queue.get_nowait()
    except queue.Empty:
        return 0, "StealthySession error: no result"


async def stealth_get(url: str) -> tuple[int, str]:
    """异步浏览器 GET."""
    return await asyncio.to_thread(_stealth_get_sync, url)


# ── JS 渲染后端 ─────────────────────────────────────────────

def _js_render_get_sync(url: str) -> tuple[int, str]:
    """同步 JS 渲染 GET — StealthySession (无 CF 等待)."""
    from scrapling.fetchers import StealthySession

    settings = get_settings()
    proxy_config = browser_proxy(url)

    hard_timeout = 35.0
    result_queue: queue.Queue = queue.Queue()

    chrome_exe = get_chromium_executable()

    def _worker():
        try:
            with StealthySession(
                headless=True,
                solve_cloudflare=False,
                block_ads=True,
                disable_resources=True,
                timeout=20000,
                google_search=False,
                proxy=proxy_config,
                executable_path=chrome_exe,
            ) as s:
                resp = s.fetch(url, headers={"Accept-Language": "zh-CN,zh;q=0.9"})
                if resp.status == 200 and len(resp.html_content) > 500:
                    result_queue.put((resp.status, resp.html_content))
                else:
                    result_queue.put((resp.status, resp.html_content or ""))
        except Exception as e:
            result_queue.put((0, f"{type(e).__name__}: {e!s}"[:80]))

    worker = threading.Thread(target=_worker, daemon=True)
    worker.start()
    worker.join(timeout=hard_timeout)

    if worker.is_alive():
        return 0, f"JS render timeout after {hard_timeout:.0f}s"

    try:
        return result_queue.get_nowait()
    except queue.Empty:
        return 0, "JS render error: no result"


async def js_render_get(url: str) -> tuple[int, str]:
    """异步 JS 渲染 GET."""
    return await asyncio.to_thread(_js_render_get_sync, url)
