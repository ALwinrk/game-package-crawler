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

ROOT = (
    Path(sys.executable).parent
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parent
)


def browser_path():
    for folder in (ROOT, ROOT.parent):
        candidate = folder / "chromium" / "chrome.exe"
        if candidate.is_file() and (
            folder == ROOT or (folder / "GamePackageCrawler.exe").is_file()
        ):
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
    return proxy, source + (
        " · 本机端口 " + str(u.port or 80) if local else " · 非本机地址已隐藏"
    )


import json, tempfile, secrets, threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from backend.core.catalog import detail_link, package_from_url, label

_CN_DATE_RE = re.compile(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日")


def _parse_cn_date(text: str) -> str | None:
    """解析中文日期格式: 2026年06月08日 → YYYY-MM-DD."""
    m = _CN_DATE_RE.search(text)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            return datetime(y, mo, d).strftime("%Y-%m-%d")
        except ValueError:
            return None
    return None


def _parse_iso_date(text: str) -> str | None:
    """解析 ISO/英文日期格式: 2026-06-08, Jun 8, 2026, June 8 2026 等."""
    import re as _re

    # 1. ISO: 2026-06-08 或 2026/06/08
    m = _re.search(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", text)
    if m:
        try:
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3))).strftime(
                "%Y-%m-%d"
            )
        except ValueError:
            pass
    # 2. 英文月份: Jun 8, 2026 / June 8 2026 / 8 Jun 2026
    _MONTHS = {
        "jan": 1,
        "feb": 2,
        "mar": 3,
        "apr": 4,
        "may": 5,
        "jun": 6,
        "jul": 7,
        "aug": 8,
        "sep": 9,
        "oct": 10,
        "nov": 11,
        "dec": 12,
    }
    m = _re.search(
        r"(\d{1,2})\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*[\s,]+(\d{4})",
        text,
        _re.IGNORECASE,
    )
    if m:
        try:
            return datetime(
                int(m.group(3)), _MONTHS[m.group(2).lower()[:3]], int(m.group(1))
            ).strftime("%Y-%m-%d")
        except ValueError:
            pass
    m = _re.search(
        r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*[\s.]+(\d{1,2})[\s,]+(\d{4})",
        text,
        _re.IGNORECASE,
    )
    if m:
        try:
            return datetime(
                int(m.group(3)), _MONTHS[m.group(1).lower()[:3]], int(m.group(2))
            ).strftime("%Y-%m-%d")
        except ValueError:
            pass
    return None


def date_of(text):
    if not isinstance(text, str):
        return None
    value = _parse_cn_date(text) or _parse_iso_date(text)
    if not value or len(value) != 10 or value < "2008-01-01":
        return None
    return value


SELECTORS = {
    "pure": ".search-result-container .apk-list a.apk-item[href]",
    "combo": ".akx-results .akx-row a.akx-row__t[href]",
}


def search_link(html, site, pkg):
    soup = BeautifulSoup(html, "html.parser")
    links = soup.select(SELECTORS[site])
    for a in links:
        url = detail_link(a["href"], site)
        if package_from_url(url) == pkg and a.get("data-dt-pkg", pkg) == pkg:
            return url
    if soup.select_one(".search-no-result,.akx-empty") and not links:
        return ""
    if links:
        raise ValueError("当前结果无完整包名匹配，未确认收录")
    raise ValueError("搜索页面结构异常")


def read_detail(url, html, site, pkg):
    soup = BeautifulSoup(html, "html.parser")
    canon = soup.select_one("link[rel=canonical][href]")
    for target in (url, canon["href"] if canon else url):
        if package_from_url(detail_link(target, site)) != pkg:
            raise ValueError("详情包名不符")
    data = {}
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            raw = json.loads(script.string or "")
        except ValueError:
            continue
        for d in (
            raw
            if isinstance(raw, list)
            else raw.get("@graph", [raw]) if isinstance(raw, dict) else []
        ):
            if (
                isinstance(d, dict)
                and package_from_url(detail_link(d.get("url") or "", site)) == pkg
                and d.get("softwareVersion")
            ):
                data = d
                break
    name = data.get("name") or label(soup.select_one(".ak-app-name,h1"))
    if not data and not (canon and name):
        raise ValueError("详情身份无法确认")
    code = None
    for el in soup.select("[data-dt-package-name]"):
        if (
            el["data-dt-package-name"] == pkg
            and el.get("data-dt-version") == data.get("softwareVersion")
            and data
        ):
            code = el.get("data-dt-version_code")

    clock = soup.select_one(".ak-id__meta time[datetime]")
    date = date_of(clock.get("datetime")) if clock else None
    date = (
        date
        or date_of(data.get("dateModified"))
        or date_of(
            label(
                soup.select_one(
                    ".details-lite-download-date,.whats-new-date,.ak-id__meta time"
                )
            )
        )
    )
    m = re.search(
        r"(\d{1,2})\s+(\d{1,2})\s*月,\s*(\d{4})",
        label(soup.select_one(".ak-id__meta")),
    )
    if not date and m:
        date = f"{m[3]}-{int(m[2]):02}-{int(m[1]):02}"
    fallback = soup.select_one(
        ".ak-id__meta bdi,.app-version-name,[itemprop=softwareVersion]"
    )
    return dict(
        version=data.get("softwareVersion")
        or ((fallback.get("content") or label(fallback)) if fallback else "")
        or None,
        app_name=name,
        version_code=code,
        release_date=date_of(date),
        file_size=data.get("fileSize"),
        whats_new=label(soup.select_one(".whats-new-content"))[:3000] or None,
    )


def inspect_page(url, status, html, final):
    if status in (401, 403, 429):
        return "访问受限", True
    if status == 407:
        return "代理要求认证", True
    if (
        urlsplit(final).netloc != urlsplit(url).netloc
        or urlsplit(final).scheme != "https"
    ):
        return "跳转至其他站点", False
    if re.search(
        r"(?i)<title[^>]*>\s*(just a moment|attention required|安全验证|正在验证|verify you are human)|id=['\"]challenge-form|/cdn-cgi/challenge-platform/[^\"']*orchestrate/",
        html,
    ):
        return "页面要求验证", True
    if status != 200:
        return "未取得正常页面", status == 503
    site = "combo" if "apkcombo.com" in url else "pure"
    if "/search" in url or PKG in url:
        lang = lambda u: urlsplit(u).path.startswith("/cn/")
        if lang(url) != lang(final) or (
            site == "combo" and not urlsplit(final).path.startswith("/zh/")
        ):
            return "语言路径改变", False
        try:
            if "/search" in url and package_from_url(detail_link(final, site)) != PKG:
                if "/search" not in urlsplit(final).path:
                    return "意外跳转", False
                target = search_link(html, site, PKG)
                return ("命中完整包名" if target else "搜索为空"), False
            fields = read_detail(final, html, site, PKG)
            version = str(fields["version"] or "")
            safe = (
                version
                if re.fullmatch(r"[0-9a-zA-Z.+_-]{1,42}", version)
                else ("格式待核" if version else "缺失")
            )
            return (
                ("搜索直达 " if "/search" in url else "")
                + f"包名核对通过，名称 {bool(fields['app_name'])}，版本 {safe}，日期 {fields['release_date'] or '缺失'}",
                False,
            )
        except ValueError as e:
            return (
                str(e)
                if str(e)
                in [
                    "当前结果无完整包名匹配，未确认收录",
                    "搜索页面结构异常",
                    "详情包名不符",
                    "详情身份无法确认",
                ]
                else "解析异常"
            ), False
    if urlsplit(final).path.rstrip("/") != urlsplit(url).path.rstrip("/"):
        return "页面路径改变，未计入", False
    combo = "apkcombo.com" in url
    soup = BeautifulSoup(html, "html.parser")
    sel = (
        "main a.nu-category-app"
        if combo
        else ".ranking-apk-list .ranking-apk-item[data-dt-app],.dt-latest-updated-android-games"
    )
    if combo and url.endswith("/game/"):
        sel += ",main section.ak-sec a.ak-tile"
    cards = soup.select(sel)
    if not cards:
        return "未识别游戏区块", False
    rows = listings("".join(map(str, cards)), "combo" if combo else "pure")
    versions = sum(bool(r["version_name"]) for r in rows)
    return f"卡片 {len(cards)}，名称及包名 {len(rows)}，含版本 {versions}", False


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


PKG = "com.garena.ffvn"
for source_name, base in [
    ("Combo", "https://apkcombo.com/zh/"),
    ("Pure 中文", "https://apkpure.net/cn/"),
    ("Pure 国际", "https://apkpure.net/"),
]:
    combo = source_name == "Combo"
    TARGETS.extend(
        [
            (
                source_name + " 包名搜索",
                base + ("search/" if combo else "search?q=") + PKG,
            ),
            (
                source_name + " 详情",
                base + "free-fire-vn/" + PKG + ("/" if combo else ""),
            ),
        ]
    )

MODES = [
    "正式版内置 Chromium · 无头临时",
    "独立持久化 · 无头",
    "独立有窗口 · 临时",
    "Chrome 扩展后台 fetch",
]
EXT = ROOT / "TestExtension"


def evaluate(i, code, html, final, elapsed):
    label, url = TARGETS[i]
    try:
        msg = inspect_page(url, code, html, final)[0] if code else "未取得响应"
    except Exception as e:
        msg = "解析失败 " + reason(e)
    log(f"{label} | HTTP {code} | {msg} | {elapsed:.1f} 秒")
    return code == 429


def visit(ctx, url):
    page = ctx.new_page()
    try:
        page.on("popup", lambda popup: popup.close())
        response = page.goto(url, wait_until="domcontentloaded", timeout=18000)
        code = response.status if response else 0
        if code != 200:
            return code, "", page.url
        page.wait_for_timeout(1800)
        return code, page.content()[:LIMIT], page.url
    finally:
        page.close()


def matrix(fetch, delay=2):
    limited = set()
    for i, (label, url) in enumerate(TARGETS):
        host = urlsplit(url).hostname
        if host in limited:
            log(label + " | 本方式收到 429，暂停该站")
            continue
        start = time.monotonic()
        try:
            if evaluate(i, *fetch(url), time.monotonic() - start):
                limited.add(host)
        except Exception as e:
            log(label + " | " + reason(e))
        if delay:
            time.sleep(delay)


def run_browser(m, offline=False):
    if m == 0:
        choices = [
            folder / "chromium" / exe
            for folder in (ROOT, ROOT.parent, Path(r"E:\game-package-crawler"))
            for exe in ("chrome-headless-shell.exe", "chrome.exe")
            if (folder / "GamePackageCrawler.exe").is_file()
            or offline
            and folder == ROOT
        ]
        path = next((c for c in choices if c.is_file()), None)
        if not path:
            log(
                "未找到正式版浏览器。请将解压目录直接放到 GamePackageCrawler.exe 旁。此项未测，不冒用系统 Chrome。"
            )
            return
    else:
        path = next(
            (
                folder / "chromium" / "chrome.exe"
                for folder in (ROOT, ROOT.parent, Path(r"E:\game-package-crawler"))
                if (folder / "chromium" / "chrome.exe").is_file()
                and ((folder / "GamePackageCrawler.exe").is_file() or folder == ROOT)
            ),
            CHROME,
        )
        if not path.is_file():
            log("未找到完整 Chromium 或 Chrome")
            return
    kwargs = dict(headless=m != 2, executable_path=str(path), timeout=24000)
    if not offline:
        proxies = {proxy_for(urlsplit(u).hostname)[0] for _, u in TARGETS}
        if len(proxies) == 1:
            addr = proxies.pop()
            if addr:
                kwargs["proxy"] = {"server": addr}
        else:
            log("各站代理存在差异，使用浏览器系统设置")
    log(
        (
            "系统 Chrome"
            if path == CHROME and ENGINE.startswith("本机")
            else "项目浏览器"
        )
        + " · "
        + path.name
    )
    with sync_playwright() as pw:

        def work(ctx):
            log("版本 " + ctx.browser.version)
            if offline:
                ctx.route(
                    "**/*",
                    lambda r: r.fulfill(
                        status=200, content_type="text/html", body="<main>TEST</main>"
                    ),
                )
                if "TEST" not in visit(ctx, TARGETS[0][1])[1]:
                    raise RuntimeError("offline")
            else:
                matrix(lambda url: visit(ctx, url))

        if m == 1:
            folder = ROOT / "DiagnosticProfile"
            log("专用目录 " + ("复用" if folder.exists() else "首次创建"))
            with pw.chromium.launch_persistent_context(
                str(folder), accept_downloads=False, **kwargs
            ) as ctx:
                work(ctx)
        else:
            with pw.chromium.launch(**kwargs) as b:
                with b.new_context(accept_downloads=False) as ctx:
                    work(ctx)


PORT = 17862


def extension(offline=False):
    token = secrets.token_hex(16)
    state = {"i": -1, "origin": "", "hits": 0}

    class Handler(BaseHTTPRequestHandler):
        timeout = 6

        def log_message(self, *args):
            pass

        def do_POST(self):
            origin = self.headers.get("Origin", "")
            try:
                if (
                    self.headers["Host"] != f"127.0.0.1:{PORT}"
                    or not re.fullmatch("chrome-extension://[a-p]{32}", origin)
                    or self.path != "/round2"
                    or self.headers.get("X-Diagnostic") != "2"
                ):
                    raise ValueError()
                size = int(self.headers["Content-Length"])
                if not 0 < size <= LIMIT * 2:
                    raise ValueError()
                data = json.loads(self.rfile.read(size))
                i = state["i"]
                if i < 0:
                    if data != {"begin": 2}:
                        raise ValueError()
                    state["origin"] = origin
                else:
                    if (
                        origin != state["origin"]
                        or data["key"] != token
                        or data["i"] != i
                    ):
                        raise ValueError()
                    code = int(data["status"])
                    if not 0 <= code <= 599:
                        raise ValueError()
                    if code:
                        evaluate(
                            i,
                            code,
                            data["html"],
                            data["final"],
                            float(data["ms"]) / 1000,
                        )
                    else:
                        log(
                            TARGETS[i][0]
                            + " | "
                            + (
                                "本方式已限流"
                                if data.get("limited")
                                else "扩展网络请求失败或超时"
                            )
                        )
                    state["hits"] += 1
                state["i"] += 1
                out = json.dumps(dict(key=token, i=i + 1)).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)
            except Exception:
                self.send_error(400)

    with HTTPServer(("127.0.0.1", PORT), Handler) as server:
        server.timeout = 0.5
        if not offline:
            log(
                "请在 120 秒内点击 Chrome 扩展「游戏诊断 2」一次，等待 RUN 变为 OK。不使用扩展可先选择 1-3。"
            )

        def listen():
            until = time.monotonic() + (15 if offline else 120)
            while state["i"] < len(TARGETS) and time.monotonic() < until:
                old = state["i"]
                server.handle_request()
                if state["i"] != old:
                    until = time.monotonic() + 45

        if offline:
            t = threading.Thread(target=listen, daemon=True)
            t.start()
            with sync_playwright() as pw, tempfile.TemporaryDirectory() as folder:
                with pw.chromium.launch_persistent_context(
                    folder,
                    headless=True,
                    executable_path=str(CHROME),
                    args=[
                        f"--disable-extensions-except={EXT}",
                        f"--load-extension={EXT}",
                    ],
                ) as ctx:
                    w = (
                        ctx.service_workers[0]
                        if ctx.service_workers
                        else ctx.wait_for_event("serviceworker", timeout=15000)
                    )
                    w.evaluate(
                        """async () => {await diagnose(async (url)=>({status:url.includes("latest-updates")?403:200,url,text:async()=>'<main>TEST</main>'}),0)}"""
                    )
                    t.join(6)
            if state["hits"] != len(TARGETS):
                raise RuntimeError("extension transport")
        else:
            listen()
        log(f"扩展返回 {state['hits']}/{len(TARGETS)}，未返回部分不计作网站失败")


def main():
    log(
        "游戏采集诊断 2.0 | "
        + dt.datetime.now().astimezone().isoformat(timespec="seconds")
        + " | "
        + platform.system()
        + " "
        + platform.release()
    )
    log(
        "固定测试包名 "
        + PKG
        + "。每个地址独立一次，403 不重试，429 暂停当前方式对应域名。"
    )
    try:
        with socket.create_connection(("127.0.0.1", 7897), timeout=2):
            log("本机 TCP 7897 可连接")
    except OSError:
        log("本机 TCP 7897 未连接")
    for host in ["apkpure.net", "apkcombo.com"]:
        try:
            log(host + " | " + proxy_for(host)[1])
        except Exception:
            log(host + " | 无法读取静态代理")
    for i, m in enumerate(MODES):
        print(i + 1, m)
    choice = (
        input(
            "回车全部（先测扩展），或输入数字 1、2、3、4 单测，123 仅测浏览器 > "
        ).strip()
        or "4123"
    )
    if not re.fullmatch("[1-4]+", choice):
        log("无效选项")
        return
    for m in [3, 0, 1, 2]:
        if str(m + 1) not in choice:
            continue
        log("\n【" + str(m + 1) + " " + MODES[m] + "】")
        try:
            if m == 3:
                extension()
            else:
                run_browser(m)
        except Exception as ex:
            log("该方式执行失败 | " + reason(ex))
    log("结束。仅发送本次 TXT 报告，请勿分享 DiagnosticProfile。")


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        sys.stdout.reconfigure(encoding="utf-8",errors="replace")
        import io, contextlib

        for index in (5, 7, 9):
            u = TARGETS[index][1]
            html = f'<link rel="canonical" href="{u}"><h1>Example</h1><span itemprop="softwareVersion">2.96.1</span><div class="ak-id__meta"><time datetime="2026-12-22"></time></div>'
            message = inspect_page(u, 200, html, u)[0]
            if "2.96.1" not in message or "2026-12-22" not in message:
                raise RuntimeError("detail")
        for index, html in [
            (
                4,
                '<div class="akx-results"><div class="akx-row"><a class="akx-row__t" href="URL">Demo</a></div></div>',
            ),
            (
                6,
                '<div class="search-result-container"><div class="apk-list"><a class="apk-item" href="URL">Demo</a></div></div>',
            ),
        ]:
            u = TARGETS[index][1]
            if (
                "命中完整包名"
                not in inspect_page(
                    u, 200, html.replace("URL", TARGETS[index + 1][1]), u
                )[0]
            ):
                raise RuntimeError("search")
        with contextlib.redirect_stdout(io.StringIO()) as output:
            matrix(lambda u: (403, "", u), 0)
        if output.getvalue().count("HTTP 403") != 10:
            raise RuntimeError("403 isolation")
        print("SEARCH_DETAIL_ISOLATION_OK")
        for i in range(3):
            run_browser(i, True)
        extension(True)
        print("ROUND2_OK")
    else:
        sys.stdout.reconfigure(errors="replace")
        name = dt.datetime.now().strftime("诊断报告2-%Y%m%d-%H%M%S.txt")
        try:
            with (ROOT / name).open("x", encoding="utf-8-sig") as report:
                main()
            print("已保存 " + name)
        except OSError:
            print("请确认已解压至可写文件夹。")
        input("按回车退出")
