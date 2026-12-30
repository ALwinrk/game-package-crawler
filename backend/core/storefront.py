"""Exact search and per-locale catalog parsing for Chrome."""

import json
import re
from urllib.parse import urlsplit, quote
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
    from backend.cron.update_tracker import date_of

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


def remember(key, pkg, url, fields):
    db = get_connection()
    with db:
        db.execute("INSERT OR REPLACE INTO chrome_links VALUES(?,?,?)", (key, pkg, url))
        db.execute(
            """INSERT OR REPLACE INTO verified_details(source,pkg,url,name,version,modified)
                    VALUES(?,?,?,?,?,?)""",
            (
                key,
                pkg,
                url,
                fields["app_name"],
                fields["version"],
                fields["release_date"],
            ),
        )
        if fields["version"] and fields["release_date"]:
            sources = (
                ("apkcombo", "apkcombo_new", "apkcombo_trending")
                if key == "apkcombo"
                else (key,)
            )
            db.executemany(
                """UPDATE daily_updates SET updated_at=?,version_name=?
              WHERE source=? AND package_name=? AND (version_name=? OR coalesce(version_name,'')='')""",
                [
                    (
                        fields["release_date"],
                        fields["version"],
                        s,
                        pkg,
                        fields["version"],
                    )
                    for s in sources
                ],
            )


def history(info, key, valid):
    db = get_connection()
    sources = (
        ("apkcombo", "apkcombo_new", "apkcombo_trending")
        if key == "apkcombo"
        else (key,)
    )
    rows = db.execute(
        """SELECT url,name,version,modified,checked FROM verified_details WHERE source=? AND pkg=?
        UNION ALL SELECT detail_url,app_name,version_name,updated_at,fetched_at FROM daily_updates
        WHERE source IN ("""
        + ",".join("?" for _ in sources)
        + """) AND package_name=? ORDER BY 5 DESC""",
        (key, info.package, *sources, info.package),
    )
    for url, name, version, modified, checked in rows:
        if url and valid(url) and version:
            info.detail_url, info.app_name, info.version, info.release_date = (
                url,
                name,
                version,
                modified,
            )
            info.listing = "历史记录"
            info.error = f"{info.error} · 上次记录 {checked} UTC"
            break
    return info


async def search(source, pkg, titles=()):
    site = "combo" if source == "APKCombo" else "pure"
    root, key = {
        "APKPure": ("https://apkpure.net/cn/", "apkpure"),
        "APKPure 国际": ("https://apkpure.net/", "apkpure_intl"),
        "APKCombo": ("https://apkcombo.com/zh/", "apkcombo"),
    }[source]
    info = ApkInfo(source, pkg, listing="待确认")
    if not PACKAGE.fullmatch(pkg):
        info.error = "包名格式错误"
        return info

    def valid(url):
        return (
            url.startswith(root)
            and package_from_url(detail_link(url, site)) == pkg
            and not (key == "apkpure_intl" and urlsplit(url).path.startswith("/cn/"))
        )

    async def resolve(final, html):
        if not valid(final):
            raise ValueError("详情地址或语言不符")
        fields = read_detail(final, html, site, pkg)
        remember(key, pkg, final, fields)
        return ApkInfo(source, pkg, detail_url=final, listing="已收录", **fields)

    try:
        if not titles:
            cached = next((u for u in index(key, pkg) if u and valid(u)), None)
            if cached:
                try:
                    return await resolve(*await bridge.load(cached, "detail"))
                except ValueError:
                    pass
        error = None
        terms = titles or [pkg]
        for term in dict.fromkeys(terms):
            if not term:
                continue
            query = (
                root
                + ("search/" if site == "combo" else "search?q=")
                + quote(term[:100], safe="")
            )
            try:
                final, html = await bridge.load(query, "search")
                if valid(final):
                    return await resolve(final, html)
                if not final.startswith(root + "search"):
                    raise ValueError("搜索语言或地址变化")
                candidate = search_link(html, site, pkg)
                if not candidate:
                    continue
                if not valid(candidate):
                    raise ValueError("搜索结果语言不符")
                info.listing = "已匹配"
                info.detail_url = candidate
                return await resolve(*await bridge.load(candidate, "detail"))
            except ValueError as exc:
                error = exc
                if info.detail_url:
                    break
        if error:
            raise error
        info.listing = "未找到"
    except (ValueError, OSError, RuntimeError) as exc:
        info.error = str(exc) or "查询超时"
        if not isinstance(exc, ValueError):
            return history(info, key, valid)
    return info


async def supplement(results, pkg):
    """Try localized titles only after package search misses. Never trust titles as identity."""
    import asyncio

    google = results.get("Google Play")
    if not bridge.session or not google or google.package != pkg:
        return

    async def retry(source):
        old = results.get(source)
        if not old or old.listing not in ("待确认", "未找到"):
            return
        if old.error and not any(
            word in old.error for word in ("无完整包名", "搜索结果语言", "搜索页面结构")
        ):
            return
        terms = [google.english_title, google.app_name]
        if source == "APKPure":
            terms.reverse()
        if not any(terms):
            return
        candidate = await search(source, pkg, terms)
        if candidate.listing != "未找到":
            results[source] = candidate

    await asyncio.gather(*(retry(s) for s in ("APKPure", "APKPure 国际", "APKCombo")))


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
    for url in (urls[:1] if bridge.automatic.get() else urls):
        try:
            html = await shared_page(url, 3 if bridge.automatic.get() else 2)
            page = parse_rows(section(html, source), site)
            if site=="combo" and any("_thumb" in r for r in page):
                import asyncio
                from backend import artwork
                await asyncio.to_thread(artwork.save_list_images,page)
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
    # Rotate bounded detail reads; a list version alone doesn't establish its date.
    db = get_connection()
    candidates = []
    for pkg, row in rows.items():
        if row["version_name"] and row.get("updated_at"):
            continue
        cached = db.execute(
            """SELECT version,modified FROM verified_details
           WHERE source=? AND pkg=? AND checked>=datetime('now','-1 day')""",
            ("apkcombo" if site == "combo" else source, pkg),
        ).fetchone()
        if not cached or not cached[1]:
            cached = db.execute(
                "SELECT version_name,updated_at FROM daily_updates WHERE source=? AND package_name=?",
                (source, pkg),
            ).fetchone()
        if (
            cached
            and cached[0]
            and cached[1]
            and row["version_name"]
            and row["version_name"] == cached[0]
        ):
            row["updated_at"] = row.get("updated_at") or cached[1]
            continue
        attempt = db.execute(
            "SELECT checked,checked>datetime('now','-6 hours') FROM detail_attempts WHERE source=? AND pkg=?",
            (source, pkg),
        ).fetchone()
        if (
            not full
            and attempt
            and attempt[1]
            and not (
                cached and row["version_name"] and row["version_name"] != cached[0]
            )
        ):
            continue
        candidates.append((attempt[0] if attempt else "", pkg))
    if not errors and not bridge.automatic.get():
        for _, pkg in sorted(candidates, key=lambda x: x[0])[:3]:
            row = rows[pkg]
            try:
                url, body = await bridge.load(row["detail_url"], "detail", 4)
                fields = read_detail(url, body, site, pkg)
                if fields["version"] and fields["version"] != row["version_name"]:
                    row["updated_at"] = None
                row.update(
                    version_name=fields["version"] or row["version_name"],
                    version_code=fields["version_code"] or "",
                    updated_at=fields["release_date"] or row.get("updated_at"),
                )
                remember("apkcombo" if site == "combo" else source, pkg, url, fields)
            except (ValueError, OSError) as exc:
                errors.append(str(exc) or "详情超时")
                if isinstance(exc, (PermissionError, ConnectionError)):
                    break
            db = get_connection()
            with db:
                db.execute(
                    "INSERT OR REPLACE INTO detail_attempts(source,pkg) VALUES(?,?)",
                    (source, pkg),
                )
    stats["pending"] = sum(
        not x["version_name"] or not x.get("updated_at") for x in rows.values()
    )
    stats["warning"] = "，".join(dict.fromkeys(errors))[:180]
    return list(rows.values())
