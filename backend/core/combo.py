"""APKCombo browser navigation and package-scoped detail parsing."""

from __future__ import annotations
import re
import time
from urllib.parse import urlsplit
from bs4 import BeautifulSoup
from playwright.async_api import Error, TimeoutError as PageTimeout
from backend.config import get_settings
from backend.core.browser_manager import get_browser_manager
from backend.core.catalog import detail_link, package_from_url, label, metadata
from backend.core.network import proxy_for


def allowed(url):
    u = urlsplit(url)
    return u.scheme == "https" and u.netloc == "apkcombo.com"


def check_response(status, html):
    if status in (403, 429):
        raise PermissionError(
            f"APKCombo Chromium HTTP {status}，暂停请求，保留本地数据"
        )
    if status != 200:
        raise RuntimeError(f"APKCombo Chromium HTTP {status}")
    if re.search(
        r'<title[^>]*>\s*(?:Just a moment|Attention Required|Security verification|Access denied)|id=["\'](?:challenge-form|cf-challenge-running)|Performing security verification',
        html,
        re.I,
    ):
        raise PermissionError("APKCombo 返回验证页面，未取得游戏数据")


# Both panel jobs and package searches share the same cooldown.
_cooldown = {}


async def render(url, kind):
    if not allowed(url) or kind not in ("list", "search", "detail"):
        raise ValueError("APKCombo 地址或页面类型无效")
    route = hash(proxy_for(url))

    def check_pause():
        until, reason = _cooldown.get(route, (0, ""))
        if until > time.monotonic():
            raise PermissionError(
                f"{reason}，{int(until-time.monotonic())+1} 秒后可重试"
            )

    check_pause()
    manager = get_browser_manager()
    page, sem = await manager.new_page(url)
    try:
        check_pause()

        async def guard(req):
            if (
                req.request.is_navigation_request()
                and req.request.frame == page.main_frame
                and not allowed(req.request.url)
            ):
                await req.abort()
            else:
                await req.fallback()

        await page.route("**/*", guard)
        timeout = max(5000, int(get_settings().request_timeout * 1000))
        response = await page.goto(url, wait_until="domcontentloaded", timeout=timeout)
        if response is None or not allowed(page.url):
            raise RuntimeError("APKCombo 未返回有效站内页面")
        check_response(response.status, await page.content())
        # Wait for data, not networkidle (analytics can keep connections open).
        ready = r"""kind => {
          if (document.querySelector('#challenge-form,#cf-challenge-running')) return true;
          if(kind==='detail') return !!document.querySelector('h1') &&
            (!!document.querySelector('[itemprop="softwareVersion"],.version,.ver-item,[data-version-name]') ||
            /\d+\.\d+/.test(document.body.innerText) ||
            [...document.querySelectorAll('script[type="application/ld+json"]')].some(s=>s.textContent.includes('softwareVersion')));
          return [...document.querySelectorAll('a[href]')].some(a =>
             !a.closest('header,nav,footer,aside') &&
             /\/[A-Za-z][\w]*(?:\.[A-Za-z][\w]*)+\/?$/.test(a.pathname));
        }"""
        try:
            await page.wait_for_function(ready, arg=kind, timeout=min(timeout, 8000))
        except PageTimeout:
            pass
        html = await page.content()
        check_response(response.status, html)
        if not allowed(page.url):
            raise ValueError("APKCombo 页面跳转至站外")
        return page.url, html
    except PermissionError as exc:
        _cooldown.setdefault(route, (0, ""))
        if _cooldown[route][0] <= time.monotonic():
            _cooldown[route] = (time.monotonic() + 300, str(exc))
        raise
    except PageTimeout as exc:
        raise TimeoutError("APKCombo Chromium 加载超时") from exc
    except Error as exc:
        code = re.search(r"net::ERR_[A-Z_]+", str(exc))
        raise ConnectionError(
            "APKCombo Chromium " + (code.group() if code else "页面读取失败")
        ) from exc
    finally:
        await manager.close_page(page, sem)


def parse_detail(url, html, package):
    soup = BeautifulSoup(html, "html.parser")
    canonical = soup.select_one("link[rel=canonical][href]")
    actual = detail_link(url, "combo")
    if not actual or package_from_url(actual) != package:
        raise ValueError("APKCombo 详情链接包名不匹配")
    if (
        canonical
        and package_from_url(detail_link(canonical["href"], "combo")) != package
    ):
        raise ValueError("APKCombo 规范链接包名不匹配")
    for el in soup.select(
        "aside,footer,nav,.related,.recommendations,.similar-apps,.other-versions"
    ):
        el.decompose()
    meta = metadata(soup)
    ver = meta.get("softwareVersion", "")
    el = soup.select_one(
        "[itemprop=softwareVersion],[data-version-name],.app-info .version,.app-header .version,.version,.ver-item"
    )
    if not ver and el:
        ver = el.get("content") or el.get("data-version-name") or label(el)
    if not ver and soup.h1:
        for line in list(soup.h1.find_all_next(string=True, limit=15)):
            if line.find_parent("h1"):
                continue
            if re.match(r"^v?\d+(?:\.\d+)+(?:\s*·|\s*\(|$)", line.strip()):
                ver = line.strip()
                break
    m = re.match(r"^\s*[vV]?(\d[\w.+-]{0,49})(?:\s|$|\()", ver)
    version = m[1] if m else None
    if version and version.endswith((".", "+")):
        version = None
    node = soup.select_one(
        "meta[name=versionCode i], [data-version-code], [data-versioncode], [itemprop=versionCode]"
    )
    code = ""
    if node:
        code = (
            node.get("data-version-code")
            or node.get("data-versioncode")
            or node.get("content")
            or label(node)
        )
    if not code:
        m = re.search(r"\((\d{1,12})\)", ver)
        code = m[1] if m else ""
    return version, code if re.fullmatch(r"\d{1,12}", code) else None, label(soup.h1)
