"""Public game catalog parsers. No network or database access."""

import json
import re
from urllib.parse import urljoin, urlsplit, parse_qs, unquote
from bs4 import BeautifulSoup

PACKAGE = re.compile(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+")
HOSTS = {
    "pure": ("apkpure.net", "apkpure.com"),
    "combo": ("apkcombo.com",),
    "vision": ("apkvision.org",),
}


def package_from_url(url):
    path = unquote(urlsplit(url).path).rstrip("/")
    part = path.split("/")[-1]
    if PACKAGE.fullmatch(part) and not part.lower().endswith(
        (".html", ".php", ".jpg", ".png", ".apk")
    ):
        return part


def detail_link(href, site):
    try:
        u = urlsplit(urljoin("https://" + HOSTS[site][0] + "/", href))
        if u.netloc not in HOSTS[site] or u.scheme not in ("https", "http"):
            return ""
        if any(
            p in u.path.split("/")
            for p in ("download", "search", "versions", "category", "ranking")
        ):
            return ""
        if site == "vision":
            if not re.fullmatch(r"/games/(?:[^/]+/)*[^/]+-\d+/?", u.path):
                return ""
        elif not package_from_url(u.path):
            return ""
        return "https://" + u.netloc + u.path
    except ValueError:
        return ""


def label(el):
    return el.get_text(" ", strip=True) if el else ""


# APKVision cards sometimes put a human date in the legacy category field.
VISION_DATE = re.compile(
    r"(?i)^(?:\d{1,2}\s+[a-z]{3,9}[, ]+\d{4}|[a-z]{3,9}\s+\d{1,2}[, ]+\d{4}|"
    r"\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}[-/]\d{1,2}[-/]\d{4}|\d{4}年\d{1,2}月\d{1,2}日)$"
)


def vision_version(text):
    value = " ".join(str(text or "").split())
    if VISION_DATE.fullmatch(value):
        return ""
    if re.fullmatch(
        r"v(?=[a-z0-9._+ -]*\d)[a-z0-9._+ -]{1,48}", value, re.I
    ) and not VISION_DATE.fullmatch(value[1:]):
        return value
    match = re.fullmatch(
        r"(?:Version\s*:?\s*)?(v?\d+(?:\.\d+)+(?:[a-z0-9+_-]*)(?:\s*\(\d+\))?|v\d+)",
        value,
        re.I,
    )
    return match.group(1) if match else ""


def vision_detail_version(soup):
    result = vision_version(metadata(soup).get("softwareVersion"))
    if result:
        return result
    for node in soup.select(
        ".ver-top-version:not(.ver-top-edition):not(.ver-top-status),.gplay-vchecker-site-version,[itemprop=softwareVersion],.appinfo-version,.appinfo-version-name,.app-version,.version-name,[data-app-version],.version"
    ):
        if node.find_parent(["aside", "footer", "nav"]) or node.find_parent(
            class_=["related", "main-news", "mainb-item"]
        ):
            continue
        result = vision_version(
            node.get("content") or node.get("data-app-version") or label(node)
        )
        if result:
            return result
    for node in soup.select("tr"):
        fields = node.select("th,td")
        if len(fields) > 1 and label(fields[0]).lower().strip(": ") in (
            "version",
            "current version",
            "latest version",
        ):
            result = vision_version(label(fields[1]))
            if result:
                return result
    current = soup.select_one(".apk-version-number")
    if current and vision_version(label(current)):
        return vision_version(label(current))
    for node in soup.select("h1,title"):
        m = re.search(r"(?i)\bv(\d+(?:\.\d+)+[a-z0-9_-]*)\b", label(node))
        if m:
            return m[1]
    return ""


def vision_home(html, source):
    root = BeautifulSoup(html, "html.parser")
    panel = root.select_one(
        "#home-games-updated" if source == "apkvision_updated" else "#home-games-newest"
    )
    return (
        "".join(str(a) for a in panel.select("a.apk-browse-card[href]"))
        if panel
        else ""
    )


def card_icon(card, detail):
    """Use lazy-loaded artwork from this card only. Ignore placeholders and badges."""
    for image in card.select("picture source, img"):
        for attr in ("data-src","data-lazy-src","data-original","data-srcset","data-lazy-srcset","srcset","src"):
            raw = (image.get(attr) or "").strip()
            if not raw or raw.startswith(("data:", "blob:", "file:")):
                continue
            try:
                url = urljoin(detail,raw.split()[0].rstrip(","))
                parsed = urlsplit(url)
                if re.search(r"(placeholder|transparent|default[-_]icon|blank\.|loading\.|spacer\.|badge\.)",parsed.path,re.I):
                    continue
                if parsed.scheme in ("https","http") and parsed.hostname and not parsed.username:
                    return url
            except ValueError:
                continue
    return ""


def listings(html, site):
    soup = BeautifulSoup(html, "html.parser")
    rows = {}
    for noise in soup.select(
        ".ak-sugg,[role=listbox],.dt-pre-register-games,.dt-latest-updated-android-apps,.dt-popular-android-apps"
    ):
        noise.decompose()
    selectors = {
        "combo": "a.nu-category-app,a.ak-tile",
        "pure": ".ranking-apk-item .apk-title,.dt-latest-updated-android-games a.apk-item",
    }
    nodes = soup.select(selectors[site]) if site in selectors else []
    for a in nodes or soup.select("a[href]"):
        if not a.has_attr("href"):
            continue
        if a.find_parent(["nav", "aside", "header", "footer"]) or a.find_parent(
            class_=["search-history", "search-suggest", "suggestions"]
        ):
            continue
        url = detail_link(a["href"], site)
        if not url:
            continue
        pkg = package_from_url(url) or ""
        card = a.find_parent(attrs={"data-dt-app": pkg}) if pkg else None
        if site == "pure" and (
            a.get("data-dt-pkg", pkg) != pkg
            or (a.find_parent(attrs={"data-dt-app": True}) and not card)
        ):
            continue
        if not card:
            card = (
                a.find_parent(
                    class_=[
                        "main-news",
                        "mainb-item",
                        "apk-games-card",
                        "apk-browse-card",
                        "ranking-apk-item",
                        "l_item",
                        "app-item",
                    ]
                )
                or a
            )
        if (
            site == "pure"
            and card is a
            and soup.select_one(".ranking-apk-item[data-dt-app]")
        ):
            continue
        img = card.select_one("img")
        icon = card_icon(card, url)
        title = label(
            card.select_one(
                ".nu-category-app-copy strong,.ak-tile__n,.apk-browse-card__title,.apk-games-card__title,.main-news-title,.mainb-title,.apk-title,.name,.app-name,h2,h3"
            )
        )
        name = (
            title
            or a.get("title")
            or (img and img.get("alt"))
            or label(card.select_one("p"))
            or next(a.stripped_strings, "")
        )
        name = re.sub(r"\s+(?:MOD APK|APKs?|XAPK)$", "", name.strip(), flags=re.I)
        if not name or name.lower() in ("download", "下载", "安装", "install"):
            continue
        version = label(
            card.select_one(
                ".nu-category-version,.apk-games-card__version,.mainb-cat,.main-news-cat,.info-sdk span,.version,[itemprop=softwareVersion]"
            )
        )
        if not version:
            version = label(card.select_one(".info-sdk")).split(" by ")[0]
        listed_date = label(card.select_one(".apk-date,time,.update-date"))
        if site == "vision":
            pkg=vision_package(card) or pkg
            for field in card.select(
                ".mainb-cat,.main-news-cat,.apk-games-card__version,.version,time"
            ):
                text = label(field)
                if VISION_DATE.fullmatch(text):
                    listed_date = text
            stamp = card.select_one("time[datetime],[itemprop=dateModified][content],[data-date]")
            if stamp:
                listed_date = stamp.get("datetime") or stamp.get("content") or stamp.get("data-date") or listed_date
            version = next(
                (
                    v
                    for el in card.select(
                        ".apk-browse-card__version,.apk-games-card__version,.version,[itemprop=softwareVersion],.mainb-cat,.main-news-cat"
                    )
                    if (v := vision_version(label(el)))
                ),
                "",
            )
        if site == "combo":
            ver_el = card.select_one('[itemprop="softwareVersion"],[data-version-name]')
            if ver_el:
                version = (
                    ver_el.get("content") or ver_el.get("data-version-name") or version
                )
            match = re.search(
                r"(?:^|\s)v?(\d+(?:\.\d+)*[a-zA-Z0-9.+_-]*)\s+(?:XAPK|APK|APKS)\b",
                label(card),
                re.I,
            )
            if match and not version:
                version = match[1]
            if match and name == label(card):
                name = name[: match.start()].strip()
            if not name:
                continue
        key = pkg or url
        if (
            key in rows
            and (rows[key]["version_name"] or not version)
            and (rows[key]["icon_url"] or not icon)
        ):
            continue
        rows[key] = dict(
            app_name=name,
            package_name=pkg,
            detail_url=url,
            icon_url=icon,
            version_name=version,
            download_count=(
                label(card.select_one(".download-count,.downloads,p:nth-of-type(2)"))
                if site == "combo"
                else ""
            ),
            updated_at=None,
            _date=listed_date,
        )
        if site=="combo" and img and img.get("data-local-thumb"):
            rows[key]["_thumb"]=img["data-local-thumb"]
    return list(rows.values())


def vision_key(url):
    u=urlsplit(url or "")
    if u.hostname not in ("apkvision.org","www.apkvision.org"):return ""
    return u.path.rstrip("/")


def vision_checked_empty(soup):
    # A list omission, error page or partial response is not evidence of a port.
    if soup.select_one("#challenge-form,#challenge-running,.g-recaptcha"):return False
    if not soup.select_one("h1") or not soup.select_one(".appinfo, .appinfo-table, .apk-version-number, .appinfo-package, table tr, .apk-download"):return False
    return not vision_package(soup)


def vision_package(soup):
    for node in [soup,*soup.select("[data-package],[data-pkg],[data-package-name],[itemprop=identifier]")]:
        for attr in ("data-package","data-pkg","data-package-name","content"):
            value=(node.get(attr) or "").strip()
            if PACKAGE.fullmatch(value):return value
    for tr in soup.select("tr"):
        cells=tr.select("th,td")
        if len(cells)>=2 and re.fullmatch(r"(?:package(?: name| id)?|application id|包名|软件包名称)[:：]?",label(cells[0]),re.I):
            value=label(cells[1])
            if PACKAGE.fullmatch(value):return value
    for el in soup.select(
        ".appinfo-package-name,.appinfo-package td,[data-package-name]"
    ):
        for v in (el.get("data-package-name", ""), label(el), el.get("title", "")):
            if PACKAGE.fullmatch(v):
                return v
    for a in soup.select('a[href*="details"]'):
        u = urlsplit(a["href"])
        if (u.hostname == "play.google.com" and u.path == "/store/apps/details") or (
            u.scheme == "market" and u.netloc == "details"
        ):
            pkg = parse_qs(u.query).get("id", [""])[0]
            if PACKAGE.fullmatch(pkg):
                return pkg
    return ""


def metadata(soup):
    result = {}
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.string or "")
        except (ValueError, RecursionError):
            continue
        nodes = data if isinstance(data, list) else [data]
        for node in nodes:
            if not isinstance(node, dict):
                continue
            if isinstance(node.get("@graph"), list):
                nodes.extend(node["@graph"])
            for key in ("dateModified", "datePublished", "softwareVersion"):
                if isinstance(node.get(key), str):
                    result.setdefault(key, node[key])
    return result


def cached_link(site, package):
    """Reuse a previously validated slug, never the cached version number."""
    import sqlite3
    from backend.db.database import get_connection

    conn = get_connection()
    try:
        sources = {
            "pure": ("apkpure", "apkpure"),
            "combo": ("apkcombo", "apkcombo_trending"),
            "vision": ("apkvision_new", "apkvision_updated"),
        }
        row = conn.execute(
            "SELECT detail_url FROM daily_updates WHERE package_name=? AND source IN (?,?) ORDER BY id DESC LIMIT 1",
            (package, *sources[site]),
        ).fetchone()
        if row and row[0]:
            url = detail_link(row[0], site)
            if site == "vision" or package_from_url(url) == package:
                return url
    except sqlite3.OperationalError:
        pass
    finally:
        conn.close()
    return ""


def exact_link(html, site, package):
    soup = BeautifulSoup(html, "html.parser")
    for a in soup.select("a[href]"):
        url = detail_link(a["href"], site)
        if url and package_from_url(url) == package:
            return url
    return ""
