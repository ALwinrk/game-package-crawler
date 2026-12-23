"""Exact search and per-locale catalog parsing for Chrome."""

import json
import re
from urllib.parse import urlsplit
from bs4 import BeautifulSoup
from backend.core import bridge
from backend.core.catalog import PACKAGE, detail_link, package_from_url, label
from backend.db.database import get_connection
from backend.models.schemas import ApkInfo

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
            else raw.get("@graph", [raw])
            if isinstance(raw, dict)
            else []
        ):
            if (
                isinstance(d, dict)
                and package_from_url(detail_link(d.get("url") or "", site)) == pkg
                and d.get("softwareVersion")
            ):
                data = d
                break
    name = data.get("name") or label(soup.h1)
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
    from backend.cron.update_tracker import date_of

    date = data.get("dateModified") or label(
        soup.select_one(".details-lite-download-date,.whats-new-date")
    )
    m = re.search(
        r"(\d{1,2})\s+(\d{1,2})\s*月,\s*(\d{4})",
        label(soup.select_one(".ak-id__meta") or soup)[:450],
    )
    if not date and m:
        date = f"{m[3]}-{int(m[2]):02}-{int(m[1]):02}"
    return dict(
        version=data.get("softwareVersion")
        or label(soup.select_one(".app-version-name,[itemprop=softwareVersion]"))
        or None,
        app_name=name,
        version_code=code,
        release_date=date_of(date),
        file_size=data.get("fileSize"),
        whats_new=label(soup.select_one(".whats-new-content"))[:3000] or None,
    )


def index(source, pkg, save=None):
    db = get_connection()
    try:
        if save:
            db.execute(
                "INSERT OR REPLACE INTO chrome_links VALUES(?,?,?)", (source, pkg, save)
            )
            db.commit()
            return
        return [
            r[0]
            for r in db.execute(
                """SELECT url FROM chrome_links WHERE source=? AND pkg=?
        UNION ALL SELECT detail_url FROM daily_updates WHERE source=? AND package_name=?""",
                (source, pkg, source, pkg),
            )
        ]
    finally:
        db.close()


async def search(source, pkg):
    site = "combo" if source == "APKCombo" else "pure"
    root, key = {
        "APKPure": ("https://apkpure.net/cn/", "apkpure"),
        "APKPure 国际": ("https://apkpure.net/", "apkpure_intl"),
        "APKCombo": ("https://apkcombo.com/zh/", "apkcombo"),
    }[source]
    query = root + ("search/" if site == "combo" else "search?q=") + pkg
    info = ApkInfo(source, pkg, listing="待确认")

    def valid(url):
        return (
            url.startswith(root)
            and package_from_url(detail_link(url, site)) == pkg
            and not (key == "apkpure_intl" and urlsplit(url).path.startswith("/cn/"))
        )

    try:
        if not PACKAGE.fullmatch(pkg):
            raise ValueError("包名格式错误")
        cached = next((u for u in index(key, pkg) if valid(u)), None)
        for candidate in [cached, None] if cached else [None]:
            try:
                if not candidate:
                    final, html = await bridge.load(query, "search")
                    if valid(final):
                        candidate = final
                    else:
                        if not final.startswith(root + "search"):
                            raise ValueError("搜索语言或地址变化")
                        candidate = search_link(html, site, pkg)
                        if not candidate:
                            info.listing = "未找到"
                            return info
                        if not valid(candidate):
                            raise ValueError("搜索结果语言不符")
                        info.listing = "已匹配"
                        info.detail_url = candidate
                        final, html = await bridge.load(candidate, "detail")
                else:
                    final, html = await bridge.load(candidate, "detail")
                if not valid(final):
                    raise ValueError("详情地址不符")
                fields = read_detail(final, html, site, pkg)
                index(key, pkg, final)
                return ApkInfo(
                    source, pkg, detail_url=final, listing="已收录", **fields
                )
            except ValueError:
                if candidate == cached and cached:
                    cached = None
                    continue
                raise
    except (ValueError, OSError, RuntimeError) as exc:
        info.error = str(exc) or "查询超时"
    return info


def section(html, source):
    soup = BeautifulSoup(html, "html.parser")
    if source.startswith("apkpure"):
        cards = soup.select(
            ".ranking-apk-list .ranking-apk-item[data-dt-app],.dt-latest-updated-android-games"
        )
    elif source == "apkcombo_trending":
        cards = soup.select("main a.nu-category-app")
    else:
        cards = []
        for sec in soup.select("main section.ak-sec"):
            heading = label(sec.select_one("h2,h3")).strip()
            if (
                source == "apkcombo_new"
                and heading.startswith(("最新发布", "New Releases"))
            ) or (
                source == "apkcombo"
                and heading.startswith(
                    ("下载量最高", "本周热门", "Top Downloads", "Trending")
                )
            ):
                cards.extend(sec.select("a.ak-tile"))
        if source == "apkcombo":
            cards.extend(soup.select("main a.nu-category-app"))
    if not cards:
        raise ValueError("未找到对应游戏区块")
    return "<main>" + "".join(map(str, cards)) + "</main>"


_pages = {}


async def shared_page(url, rank):
    import asyncio

    if url not in _pages:
        task = asyncio.create_task(bridge.load(url, "list", rank))
        _pages[url] = task
        task.add_done_callback(lambda _: _pages.pop(url, None))
    final, html = await asyncio.shield(_pages[url])
    if urlsplit(final).path.rstrip("/") != urlsplit(url).path.rstrip("/"):
        raise ValueError("榜单地址或语言变化")
    return html


async def panel(source, stats, full):
    import time
    from backend.cron.update_tracker import parse_rows, APKPURE_CATEGORIES, get_settings

    stats["method"] = "Chrome 扩展"
    site = "pure" if source.startswith("apkpure") else "combo"
    if site == "pure":
        root = "https://apkpure.net/" + ("cn/" if source == "apkpure" else "")
        categories = APKPURE_CATEGORIES[1:]
        rotation = categories[int(time.time() // 1800) % len(categories)]
        urls = [root + "ranking/latest-updated-android-games", root]
        urls.extend(
            root + "ranking/latest-updated-" + c
            for c in (categories if full else [rotation])
        )
    else:
        base = "https://apkcombo.com/zh/category/game/"
        urls = [base]
        if source == "apkcombo_trending":
            base += "latest-updates/"
            urls = [base] + [
                base + f"?page={i}"
                for i in range(2, get_settings().daily_updates_pages + 1)
            ]
    rows = {}
    errors = []
    for url in urls:
        try:
            html = await shared_page(url, 2 if full else 3)
            page = parse_rows(section(html, source), site)
            stats["raw"] = stats.get("raw", 0) + len(page)
            before = len(rows)
            for row in page:
                pkg = row["package_name"]
                if pkg not in rows or (
                    not rows[pkg]["version_name"] and row["version_name"]
                ):
                    rows[pkg] = row
            stats["count"] = len(rows)
            if "?page=" in url and before == len(rows):
                break
        except (OSError, ValueError) as exc:
            errors.append(str(exc) or "超时")
            if isinstance(exc, (PermissionError, ConnectionError)):
                break
    if not rows:
        raise ValueError(errors[0] if errors else "未获得有效游戏")
    # Bound enrichment to a few uncached records. Persist the list even on failure.
    db = get_connection()
    try:
        known = {
            r[0]
            for r in db.execute(
                "SELECT package_name FROM daily_updates WHERE source=? AND version_name!='' AND fetched_at>datetime('now','-1 day')",
                (source,),
            )
        }
    finally:
        db.close()
    if not errors:
        for row in [
            r
            for r in rows.values()
            if not r["version_name"] and r["package_name"] not in known
        ][:3]:
            try:
                url, body = await bridge.load(row["detail_url"], "detail", 4)
                fields = read_detail(url, body, site, row["package_name"])
                row.update(
                    version_name=fields["version"] or "",
                    version_code=fields["version_code"] or "",
                    updated_at=fields["release_date"] or row.get("updated_at"),
                )
            except (ValueError, OSError) as exc:
                errors.append(str(exc) or "详情超时")
                if isinstance(exc, PermissionError):
                    break
    stats["pending"] = sum(
        not x["version_name"] and x["package_name"] not in known for x in rows.values()
    )
    stats["warning"] = "，".join(dict.fromkeys(errors))[:180]
    return list(rows.values())
