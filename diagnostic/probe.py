"""Independent Windows compatibility probe. No application config or database."""
import datetime as dt
import os
from pathlib import Path
import platform
import re
import socket
import sys
import time
from urllib import request
from urllib.parse import urlsplit

import requests
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright
from backend.core.catalog import listings

ROOT = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
def browser_path():
    for folder in (ROOT, ROOT.parent):
        candidate = folder / "chromium" / "chrome.exe"
        if candidate.is_file() and (folder == ROOT or (folder / "GamePackageCrawler.exe").is_file()):
            return candidate, "同目录或正式版 Chromium"
    for env in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        if os.getenv(env):
            candidate = Path(os.environ[env]) / "Google/Chrome/Application/chrome.exe"
            if candidate.is_file():
                return candidate, "本机 Chrome（独立临时环境）"
    return ROOT / "chromium" / "chrome.exe", "未找到完整浏览器"


CHROME, ENGINE = browser_path()
TARGETS = [
    ("Combo 最近更新", "https://apkcombo.com/zh/category/game/latest-updates/"),
    ("Pure 中文", "https://apkpure.net/cn/ranking/latest-updated-android-games"),
    ("Combo 游戏分类", "https://apkcombo.com/zh/category/game/"),
    ("Pure 国际", "https://apkpure.net/ranking/latest-updated-android-games"),
]
LIMIT = 8 * 1024 * 1024
MODES = ["无头 Chromium", "有窗口 Chromium", "HTTP"]
report = None


def log(line):
    if report:
        report.write(line + "\n")
        report.flush()
    print(line, flush=True)


def proxy_for(host):
    system = getattr(request, "getproxies_registry", lambda: {})()
    if system:
        if request.proxy_bypass_registry(host):
            return None, "Windows 例外直连"
        proxy = system.get("https")
        source = "Windows 手动系统代理"
    else:
        proxies = request.getproxies_environment()
        proxy = proxies.get("https") or proxies.get("all")
        if request.proxy_bypass_environment(host):
            proxy = None
        source = "环境代理"
    if not proxy:
        return None, "未选用静态代理（不解析 PAC）"
    u = urlsplit(proxy)
    if u.username is not None or u.scheme != "http" or not u.hostname:
        raise ValueError("unsupported")
    local = u.hostname in ("localhost", "127.0.0.1", "::1")
    return proxy, source + (" · 本机端口 " + str(u.port or 80) if local else " · 非本机地址已隐藏")


def inspect_page(url, status, html, final):
    if status in (401, 403, 429):
        return "访问受限", True
    if status == 407:
        return "代理要求认证", True
    if urlsplit(final).netloc != urlsplit(url).netloc or urlsplit(final).scheme != "https":
        return "跳转至其他站点", False
    if re.search(r"(?i)<title[^>]*>\s*(just a moment|attention required|安全验证|正在验证|verify you are human)|id=['\"]challenge-form|/cdn-cgi/challenge-platform/[^\"']*orchestrate/", html):
        return "页面要求验证", True
    if status != 200:
        return "未取得正常页面", status == 503
    if urlsplit(final).path.rstrip("/") != urlsplit(url).path.rstrip("/"):
        return "页面路径改变，未计入", False
    combo = "apkcombo.com" in url
    soup = BeautifulSoup(html, "html.parser")
    sel = "main a.nu-category-app" if combo else ".ranking-apk-list .ranking-apk-item[data-dt-app],.dt-latest-updated-android-games"
    if combo and url.endswith("/game/"):
        sel += ",main section.ak-sec a.ak-tile"
    cards = soup.select(sel)
    if not cards:
        return "未识别游戏区块", False
    rows = listings("".join(map(str, cards)), "combo" if combo else "pure")
    versions = sum(bool(r["version_name"]) for r in rows)
    return f"卡片 {len(cards)}，名称及包名 {len(rows)}，含版本 {versions}", False


def fetch(url, proxy, browser):
    if browser is None:
        with requests.Session() as s:
            s.trust_env = False
            with s.get(url, proxies={"https": proxy} if proxy else {}, timeout=(8, 15),
                       stream=True, allow_redirects=False) as r:
                if r.status_code not in (200, 503):
                    return r.status_code, "", r.url
                data = bytearray()
                for chunk in r.iter_content(65536):
                    data.extend(chunk)
                    if len(data) > LIMIT:
                        raise OverflowError
                return r.status_code, data.decode("utf8", "replace"), r.url
    with browser.new_context(accept_downloads=False, service_workers="block",
                             proxy={"server": proxy} if proxy else None) as ctx:
        page = ctx.new_page()
        page.on("popup", lambda tab: tab.close())
        resp = page.goto(url, wait_until="domcontentloaded", timeout=23000)
        code = resp.status if resp else 0
        if code == 200:
            page.wait_for_timeout(1800)
        return code, page.content()[:LIMIT], page.url


def reason(exc):
    code = re.search(r"net::(ERR_[A-Z_]+)", str(exc))
    if code:
        return code[1]
    if isinstance(exc, requests.exceptions.ProxyError):
        return "代理连接失败"
    if isinstance(exc, requests.exceptions.SSLError):
        return "TLS 证书错误"
    if "timeout" in type(exc).__name__.lower():
        return "超时"
    return type(exc).__name__


def run_mode(mode, browser, routes, paused):
    for label, url in TARGETS:
        host = urlsplit(url).hostname
        if host in paused:
            log(label + " | 已暂停该域名，跳过")
            continue
        start = time.monotonic()
        try:
            status, html, final = fetch(url, routes[host], browser)
            result, stop = inspect_page(url, status, html, final)
            if stop:
                paused.add(host)
            msg = f"HTTP {status} | {result}"
        except Exception as exc:
            msg = reason(exc)
        log(f"{label} | {msg} | {time.monotonic()-start:.1f} 秒")
        time.sleep(1)


def selftest():
    pure = '<div class="ranking-apk-list"><div class="ranking-apk-item" data-dt-app="org.demo.game"><a class="apk-title" href="/x/org.demo.game">Demo</a><span class="version">1.2</span></div></div>'
    combo = '<main><a class="nu-category-app" href="/zh/demo/org.demo.game/">Demo <span class="nu-category-version">1.2</span></a></main>'
    with sync_playwright() as pw:
        for headless in (True, False):
            with pw.chromium.launch(executable_path=str(CHROME), headless=headless) as browser:
                for _, url in TARGETS[:2]:
                    with browser.new_context() as ctx:
                        page = ctx.new_page()
                        page.route("**/*", lambda r: r.fulfill(content_type="text/html", body=combo if "combo" in url else pure))
                        resp = page.goto(url)
                        result, stop = inspect_page(url, resp.status, page.content(), page.url)
                        if "含版本 1" not in result or stop:
                            raise RuntimeError(result)
                        for code in (403, 429):
                            if not inspect_page(url, code, "", url)[1]:
                                raise RuntimeError("pause")
    print("DIAGNOSTIC_SMOKE_OK")


def main():
    log("游戏采集独立诊断 Lite 1.1 | 基于 v4.1.1 列表解析 | " + dt.datetime.now().astimezone().isoformat(timespec="seconds"))
    log(ENGINE)
    log(platform.system() + " " + platform.release() + " / " + platform.machine())
    log("优先测试静默运行。遇到拒绝、验证或限流，本轮暂停对应域名。窗口测试会自动关闭。")
    log("测试仅统计列表字段，不请求详情。端口连通不代表规则命中或实际出口。")
    try:
        with socket.create_connection(("127.0.0.1", 7897), timeout=2):
            log("本机 TCP 7897 可连接")
    except OSError:
        log("本机 TCP 7897 未连接")
    routes, paused = {}, set()
    for host in ("apkcombo.com", "apkpure.net"):
        try:
            routes[host], desc = proxy_for(host)
            log(host + " | " + desc)
        except Exception:
            paused.add(host)
            log(host + " | 代理配置不支持或读取失败，跳过")
    for mode in MODES:
        log("\n【" + mode + "】")
        if len(paused) == 2:
            log("没有可测试的域名")
            break
        try:
            if mode == "HTTP":
                run_mode(mode, None, routes, paused)
            elif CHROME.is_file():
                with sync_playwright() as pw:
                    with pw.chromium.launch(executable_path=str(CHROME), headless=mode == MODES[0], timeout=25000) as browser:
                        log("Chromium " + browser.version)
                        run_mode(mode, browser, routes, paused)
            else:
                log("请将诊断程序放在含 chromium/chrome.exe 的正式版目录，或安装 Chrome")
        except Exception as exc:
            log("模式运行失败 | " + reason(exc))
    log("\n诊断完成。请仅发送本次生成的诊断报告 TXT。")


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        selftest()
    else:
        sys.stdout.reconfigure(errors="replace")
        name = dt.datetime.now().strftime("诊断报告-%Y%m%d-%H%M%S.txt")
        try:
            with (ROOT / name).open("x", encoding="utf-8-sig") as report:
                main()
            print("已保存至程序目录 " + name)
        except OSError:
            print("写入失败，请完整解压至有写入权限的新目录后运行。")
        if "--no-pause" not in sys.argv:
            input("按回车键退出")
