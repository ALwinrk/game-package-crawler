"""游戏面板采集、定时调度与事务存储。"""

from __future__ import annotations

from backend.core import bridge, storefront
from curl_cffi import requests
from backend.core.catalog import (
    listings,
    metadata,
    vision_package,
    vision_detail_version,
    vision_home,
    package_from_url,
    HOSTS,
)
import asyncio
import re
import threading
from datetime import datetime, timezone, timedelta
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from backend.config import get_settings
from backend.core.http_client import is_cloudflare_block
from backend.db.database import get_connection
from backend.logging_setup import get_logger

logger = get_logger()

_last_modified: datetime | None = None
_last_modified_lock = threading.Lock()
_DETAIL_SEMAPHORE = asyncio.Semaphore(5)  # 详情页并发限制


def set_last_modified(dt: datetime) -> None:
    with _last_modified_lock:
        global _last_modified
        _last_modified = dt


def get_last_modified() -> datetime | None:
    with _last_modified_lock:
        return _last_modified


# v3.2: 砍掉低价值分类 (卡牌/赌场/知识问答/文字/音乐/益智/教育/桌面棋类)
APKPURE_CATEGORIES = [
    "android-games",
    "action-games",
    "adventure-games",
    "arcade-games",
    "casual-games",
    "racing-games",
    "role-playing-games",
    "simulation-games",
    "sports-games",
    "strategy-games",
]

# 排除关键词: 休闲益智/纸牌/赌场/音乐/知识问答/文字/教育类游戏
_GAME_EXCLUDE_KEYWORDS = [
    "solitaire",
    "puzzle",
    "word",
    "trivia",
    "quiz",
    "casino",
    "bingo",
    "mahjong",
    "sudoku",
    "domino",
    "card",
    "poker",
    "slot",
    "roulette",
    "blackjack",
    "ludo",
    "chess",
    "checkers",
    "board",
    "music",
    "piano",
    "coloring",
    "drawing",
    "painting",
    "educational",
    "kids",
    "baby",
    "coloring book",
    "match 3",
    "merge",
    "dress up",
    "makeover",
    "接龙",
    "纸牌",
    "拼图",
    "填字",
    "数独",
    "麻将",
    "音乐",
    "涂色",
    "棋牌",
    "博彩",
    "赌场",
    "彩票",
    "斗地主",
    "德扑",
]
_GAME_EXCLUDE_KEYWORDS.extend([s.capitalize() for s in _GAME_EXCLUDE_KEYWORDS])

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
    if not isinstance(text,str):
        return None
    value = _parse_cn_date(text) or _parse_iso_date(text)
    if not value or len(value)!=10 or value < "2008-01-01":
        return None
    return value


def _extract_pkg_from_href(href):
    return package_from_url(href)


def parse_rows(html, site):
    rows = listings(html, site)
    if not rows:
        raise ValueError("列表解析为空，请检查页面结构或访问权限")
    result = []
    for row in rows:
        row["updated_at"] = date_of(row.pop("_date"))
        if site != "vision" and not any(marker in html for marker in ("nu-category-app","ak-tile","ranking-apk-item","dt-latest-updated-android-games")) and any(
            k in row["app_name"].lower() for k in _GAME_EXCLUDE_KEYWORDS
        ):
            continue
        result.append(row)
    return result


def _parse_apkpure_html(html):
    return parse_rows(html, "pure")


def _parse_apkcombo_html(html):
    return parse_rows(html, "combo")


def panel_proxy(url, configured):
    from backend.core.network import select

    return select(url, configured)[0]


def _read(url):
    settings = get_settings()
    for _ in range(4):
        u = urlparse(url)
        if u.scheme != "https" or not any(
            u.netloc in hosts for hosts in HOSTS.values()
        ):
            raise ValueError("站外重定向已停止")
        proxy = panel_proxy(url, settings.proxy)
        timeout = max(5, settings.request_timeout)
        try:
            response = requests.get(
                url,
                proxy=proxy,
                timeout=timeout,
                allow_redirects=False,
                headers={
                    "Accept": "text/html,application/xhtml+xml",
                    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.7",
                },
            )
        except requests.exceptions.Timeout as exc:
            raise TimeoutError(
                f"连接超时（{timeout:g} 秒，{'已设置代理' if proxy else '未设置应用代理'}），请检查网络和代理端口"
            ) from exc
        except requests.exceptions.RequestException as exc:
            raise ConnectionError(
                f"网络请求失败（curl {exc.code}），请检查代理和网络"
            ) from exc
        if response.status_code in (301, 302, 303, 307, 308):
            from urllib.parse import urljoin

            url = urljoin(url, response.headers["Location"])
            continue
        if (
            response.status_code in (403, 429)
            or is_cloudflare_block(response.text)
            or "Attention Required! | Cloudflare" in response.text
        ):
            reason = {
                403: "站点拒绝访问，可导入浏览器保存的列表 HTML",
                429: "请求过于频繁，请稍后再试",
            }.get(response.status_code, "返回验证页面")
            raise PermissionError(f"HTTP {response.status_code} · {reason}")
        if response.status_code != 200:
            raise RuntimeError(f"HTTP {response.status_code}")
        return response.text
    raise RuntimeError("重定向次数超限")


async def _fetch_page(url):
    if urlparse(url).hostname == "apkcombo.com":
        from backend.core.combo import render

        final, html = await render(url, "list")
        if urlparse(final).path.rstrip("/") != urlparse(url).path.rstrip("/"):
            raise ValueError("APKCombo 未返回请求的列表")
        return html
    return await asyncio.to_thread(_read, url)


async def fetch_listing(url):
    try:
        return await _fetch_page(url)
    except TimeoutError:
        if bridge.automatic.get() or get_settings().retry_times < 1:
            raise
        logger.warning("列表超时，等待后重试一次 {}", url)
        await asyncio.sleep(max(1, get_settings().retry_delay))
        return await _fetch_page(url)


async def enrich(row, site):
    async with _DETAIL_SEMAPHORE:
        if site == "combo":
            from backend.core.combo import render, parse_detail

            final, html = await render(row["detail_url"], "detail")
            version, code, name = parse_detail(final, html, row["package_name"])
            if version:
                row["version_name"] = version
                row["version_code"] = code or ""
            if name:
                row["app_name"] = name
        else:
            html = await _fetch_page(row["detail_url"])
        soup = BeautifulSoup(html, "html.parser")
        meta = metadata(soup)
        if site == "vision":
            from backend.core.catalog import vision_checked_empty
            row["vision_no_pkg"]=vision_checked_empty(soup)
            row["package_name"] = vision_package(soup) or row.get("package_name","")
            row["version_name"]=vision_detail_version(soup) or row["version_name"]
            img=soup.select_one('meta[property="og:image"][content]')
            if not row.get("icon_url") and img and img["content"].startswith("https://"):
                row["icon_url"]=img["content"]
        elif not row["version_name"]:
            row["version_name"] = meta.get("softwareVersion", "")
        if not row["updated_at"]:
            dates = [meta.get("dateModified")]
            for el in soup.select(
                'meta[property="article:modified_time"],[itemprop=dateModified],time,.update-date,.ver-item,[class*=date],.app-meta span'
            ):
                dates.append(
                    el.get("datetime")
                    or el.get("content")
                    or el.get_text(" ", strip=True)
                )
            if site!="vision":
                dates.append(meta.get("datePublished"))
            row["updated_at"] = next(
                (d for text in dates if (d := date_of(text))), None
            )


_category_offset = 0


def endpoints(source, limited=False):
    global _category_offset
    if source == "apkpure":
        cats = APKPURE_CATEGORIES
        if limited:
            others = cats[1:]
            cats = cats[:1] + (others + others)[_category_offset : _category_offset + 3]
            _category_offset = (_category_offset + 3) % len(others)
        for cat in cats:
            for lang in ("cn/", ""):
                yield "pure", f"https://apkpure.net/{lang}ranking/latest-updated-{cat}"
    elif source == "apkcombo_trending":
        base = "https://apkcombo.com/zh/category/game/latest-updates/"
        for page in range(1, 1 + max(1, get_settings().daily_updates_pages)):
            yield "combo", base if page == 1 else f"{base}?page={page}"
    elif source in VISION:
        yield "vision", "https://apkvision.org/" + (
            "updated/" if source == "apkvision_updated" else "games/"
        )


VISION = ("apkvision_updated", "apkvision_new")
SOURCES = (*VISION, "apkpure", "apkpure_intl", "apkcombo_new", "apkcombo_trending")
# Site dates are calendar days. SQLite fetched_at is UTC.
VISION_DAY = "COALESCE(date(updated_at),date(fetched_at,'+8 hours'))"
VISION_WINDOW = f"{VISION_DAY} BETWEEN date('now','+8 hours','-2 days') AND date('now','+8 hours')"
STATUS = {}
LOCKS = {s: asyncio.Lock() for s in SOURCES}


_home_task=None


async def vision_front():
    global _home_task
    if not _home_task or _home_task.done():
        _home_task=asyncio.create_task(fetch_listing("https://apkvision.org/"))
    return await asyncio.shield(_home_task)


async def collect(source, stats, full_refresh=False):
    if source not in SOURCES:
        raise ValueError("未知或停用的栏目")
    if source.startswith(("apkpure","apkcombo")) and (bridge.paired.exists() or source in ("apkpure_intl","apkcombo_new")):
        return await storefront.panel(source,stats,full_refresh)
    stats["method"]="内置 Chromium" if source.startswith("apkcombo") else "HTTP"
    rows, errors = {}, []
    successes = 0
    cache = {}
    if not full_refresh:
        conn = get_connection()
        try:
            cache = {
                r[0]: tuple(r[1:])
                for r in conn.execute(
                    "SELECT detail_url,package_name,version_name,updated_at FROM daily_updates WHERE source=? AND fetched_at >= datetime('now','-3 hours') AND package_name NOT LIKE '@%'",
                    (source,),
                )
            }
        finally:
            conn.close()
    for site, url in endpoints(source, bool(cache)):
        try:
            raw=await fetch_listing(url)
            if site=="vision" and "home-games-" in raw:
                raw=vision_home(raw,source)
            page=parse_rows(raw,site)
            successes += 1
            for item in page:
                key = item["package_name"] or item["detail_url"]
                prev = rows.get(key)
                if not prev or (item["updated_at"] or "") > (prev["updated_at"] or ""):
                    rows[key] = item
            stats["count"] = len(rows)
        except Exception as exc:
            errors.append(str(exc)[:100])
            logger.warning("{} {} {}", source, url, exc)
            if isinstance(exc, PermissionError):
                raise
            if (
                isinstance(exc, (PermissionError, ConnectionError, TimeoutError))
                or source == "apkcombo_trending"
            ):
                break
        if bridge.automatic.get(): break
        if site in ("pure", "combo"):
            await asyncio.sleep(1.25)
    if source in VISION and not any(re.search("403|429|验证|受限|拒绝",e) for e in errors) and (not successes or any(not r["version_name"] for r in rows.values())):
        try:
            cards=vision_home(await vision_front(),source)
            if cards:
                for item in parse_rows(cards,"vision"):
                    key=item["detail_url"]
                    if key in rows:
                        for attr in ("version_name","icon_url","package_name"):
                            rows[key][attr]=rows[key].get(attr) or item[attr]
                    else:
                        rows[key]=item
                successes+=1
        except (OSError,RuntimeError,ValueError) as exc:
            logger.warning("APKVision 首页未补全 {}",exc)
    if not successes:
        raise RuntimeError(errors[0] if errors else "无可用入口")
    targets = []
    for r in rows.values():
        cached = cache.get(r["detail_url"])
        if (
            cached
            and cached[2]
            and r["version_name"]
            and cached[1] == r["version_name"]
            and (not r["updated_at"] or r["updated_at"] == cached[2])
        ):
            r["package_name"], _, r["updated_at"] = cached
        elif (
            site == "vision"
            or (site == "combo" and not r["version_name"])
            or (site != "combo" and not r["updated_at"])
        ):
            targets.append(r)
    if bridge.automatic.get() or errors: targets.clear()
    results = await asyncio.gather(
        *(enrich(r, site) for r in targets), return_exceptions=True
    )
    failed = [e for e in results if isinstance(e, Exception)]
    if failed:
        errors.append(f"{len(failed)} 个详情未取得，{str(failed[0])[:75]}")
    if site == "combo":
        missing = sum(not r["version_name"] for r in rows.values())
        if missing and not failed:
            errors.append(f"{missing} 款未取得版本，保留已有记录")
    if site == "vision":
        conn = get_connection()
        try:
            from backend.core.catalog import vision_key
            known={}
            for link,package in conn.execute(
                "SELECT detail_url,package_name FROM daily_updates WHERE source IN ('apkvision_new','apkvision_updated') AND package_name NOT LIKE '@%' AND package_name!=''"):
                key=vision_key(link)
                if key:known.setdefault(key,set()).add(package)
        finally:
            conn.close()
        for row in rows.values():
            if not row["package_name"]:
                url = row["detail_url"]
                matches=known.get(vision_key(url),set())
                row["package_name"] = next(iter(matches)) if len(matches)==1 else "@"+url
    unique = {r["package_name"]: r for r in rows.values()}
    stats.update(
        count=len(unique),
        pending=sum(k.startswith("@") for k in unique),
        warning="，".join(dict.fromkeys(errors))[:180],
    )
    return list(unique.values())


def _load_existing_packages(source: str) -> set[str]:
    """从数据库加载某源已有的包名集合（用于提前终止判断）."""
    conn = get_connection()
    try:
        rows = conn.execute(
            "SELECT package_name FROM daily_updates WHERE source = ?", (source,)
        ).fetchall()
        return {r[0] for r in rows}
    finally:
        conn.close()


async def save_incremental(source: str, items: list[dict]) -> None:
    """v3.4 追加入库 — INSERT OR REPLACE 合并, 超限自动删旧.

    - 新包名 → INSERT 追加
    - 已存在 → REPLACE 更新
    - 旧数据 → 保持不变
    - 总数超 panel_max_items → 删除最旧的条目
    """
    valid = items
    if not valid:
        logger.info("{} no new items to save", source)
        return

    # v3.5: 超过各源上限自动删除最旧（max_items 在外层定义，供 _sync 和 log 共用）
    settings = get_settings()
    _source_max_map = {
        "apkpure": "apkpure_display_limit",
        "apkcombo_trending": "apkcombo_trending_display_limit",
    }
    max_items = max(
        settings.panel_max_items,
        len(valid),
        getattr(settings, _source_max_map.get(source, "panel_max_items"), 300),
    )

    def _sync() -> None:
        conn = get_connection()
        try:
            conn.execute("BEGIN")
            for item in valid:
                if not item["package_name"].startswith("@"):
                    conn.execute("INSERT OR IGNORE INTO discoveries(pkg) VALUES(?)",(item["package_name"],))
                    if item.get("version_name"):
                        conn.execute("INSERT OR IGNORE INTO panel_history(source,pkg,version) VALUES(?,?,?)",
                                     (source,item["package_name"],item["version_name"]))
                if source.startswith("apkvision") and not item[
                    "package_name"
                ].startswith("@"):
                    conn.execute(
                        "DELETE FROM daily_updates WHERE source=? AND detail_url=? AND package_name LIKE '@%'",
                        (source, item["detail_url"]),
                    )
                if not all(item.get(f) for f in ("updated_at","version_name","version_code","icon_url")):
                    previous = conn.execute(
                        "SELECT updated_at,version_name,version_code,icon_url FROM daily_updates WHERE source=? AND package_name=?",
                        (source, item["package_name"]),
                    ).fetchone()
                    if previous:
                        item["icon_url"]=item.get("icon_url") or previous[3] or ""
                        if not item.get("version_name") or item.get("version_name")==previous[1]:
                            item["updated_at"] = item.get("updated_at") or previous[0]
                        if (
                            not item.get("version_name")
                            or item.get("version_name") == previous[1]
                        ):
                            item["version_code"] = (
                                item.get("version_code") or previous[2]
                            )
                        item["version_name"] = item.get("version_name") or previous[1]
                conn.execute(
                    """INSERT INTO daily_updates
                       (source, icon_url, detail_url, app_name, package_name,
                        download_count, version_name, version_code, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(source,package_name) DO UPDATE SET
                       icon_url=excluded.icon_url,detail_url=excluded.detail_url,app_name=excluded.app_name,
                       download_count=excluded.download_count,version_name=excluded.version_name,
                       version_code=excluded.version_code,updated_at=excluded.updated_at,fetched_at=CURRENT_TIMESTAMP
                       WHERE (icon_url,detail_url,app_name,download_count,version_name,version_code,updated_at)
                       IS NOT (excluded.icon_url,excluded.detail_url,excluded.app_name,excluded.download_count,
                       excluded.version_name,excluded.version_code,excluded.updated_at)""",
                    (
                        source,
                        item.get("icon_url", ""),
                        item.get("detail_url", ""),
                        item.get("app_name", ""),
                        item["package_name"],
                        item.get("download_count", ""),
                        item.get("version_name", ""),
                        item.get("version_code", ""),
                        item["updated_at"],
                    ),
                )
                if source.startswith("apkvision") and item.get("vision_no_pkg") and item["package_name"].startswith("@"):
                    conn.execute("UPDATE daily_updates SET vision_no_pkg=1 WHERE source=? AND package_name=? AND vision_no_pkg=0",(source,item["package_name"]))
                elif source.startswith("apkvision") and not item["package_name"].startswith("@"):
                    conn.execute("""UPDATE OR IGNORE daily_updates SET package_name=?,vision_no_pkg=0
                        WHERE source IN ('apkvision_new','apkvision_updated') AND detail_url=? AND package_name LIKE '@%'""",
                        (item["package_name"],item["detail_url"]))
            # Preserve the existing archive allowance plus every recent Vision row.
            protect = f"AND NOT ({VISION_WINDOW})" if source in VISION else ""
            conn.execute(
                f"""
                DELETE FROM daily_updates WHERE source = ? {protect} AND id NOT IN (
                    SELECT id FROM daily_updates WHERE source = ?
                    ORDER BY COALESCE(updated_at, date(fetched_at)) DESC, id DESC LIMIT ?
                )
            """,
                (source, source, max_items),
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    await asyncio.to_thread(_sync)
    logger.info(
        "{} incremental: {} items merged (max={})", source, len(valid), max_items
    )


async def save_updates(source: str, items: list[dict]) -> None:
    """全量入库 — 先删后插 (用于手动刷新或首次加载)."""
    if source in VISION:
        return await save_incremental(source, items)
    valid = items
    if not valid:
        logger.warning("{} no items with real dates, skipping save", source)
        return

    def _sync() -> None:
        conn = get_connection()
        try:
            conn.execute("BEGIN")
            conn.execute("DELETE FROM daily_updates WHERE source = ?", (source,))
            for item in valid:
                if not item["package_name"].startswith("@"):
                    conn.execute("INSERT OR IGNORE INTO discoveries(pkg) VALUES(?)",(item["package_name"],))
                    if item.get("version_name"):
                        conn.execute("INSERT OR IGNORE INTO panel_history(source,pkg,version) VALUES(?,?,?)",
                                     (source,item["package_name"],item["version_name"]))
                if source.startswith("apkvision") and not item[
                    "package_name"
                ].startswith("@"):
                    conn.execute(
                        "DELETE FROM daily_updates WHERE source=? AND detail_url=? AND package_name LIKE '@%'",
                        (source, item["detail_url"]),
                    )
                conn.execute(
                    """INSERT INTO daily_updates
                       (source, icon_url, detail_url, app_name, package_name,
                        download_count, version_name, version_code, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        source,
                        item.get("icon_url", ""),
                        item.get("detail_url", ""),
                        item.get("app_name", ""),
                        item["package_name"],
                        item.get("download_count", ""),
                        item.get("version_name", ""),
                        item.get("version_code", ""),
                        item["updated_at"],
                    ),
                )
                if source.startswith("apkvision") and item.get("vision_no_pkg") and item["package_name"].startswith("@"):
                    conn.execute("UPDATE daily_updates SET vision_no_pkg=1 WHERE source=? AND package_name=? AND vision_no_pkg=0",(source,item["package_name"]))
                elif source.startswith("apkvision") and not item["package_name"].startswith("@"):
                    conn.execute("""UPDATE OR IGNORE daily_updates SET package_name=?,vision_no_pkg=0
                        WHERE source IN ('apkvision_new','apkvision_updated') AND detail_url=? AND package_name LIKE '@%'""",
                        (item["package_name"],item["detail_url"]))
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    await asyncio.to_thread(_sync)
    logger.info("{} full save: {} items to DB", source, len(valid))


# ── 熔断器 ───────────────────────────────────────────────


async def is_circuit_open(source):
    def _sync():
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT is_open, open_until FROM daily_updates_circuit_breaker WHERE source = ?",
                (source,),
            )
            row = cur.fetchone()
            if row and row[0] and row[1]:
                open_until = datetime.fromisoformat(row[1])
                if datetime.now() < open_until:
                    return True
                conn.execute(
                    "UPDATE daily_updates_circuit_breaker SET is_open=0, consecutive_failures=0, open_until=NULL WHERE source=?",
                    (source,),
                )
                conn.commit()
        finally:
            conn.close()
        return False

    return await asyncio.to_thread(_sync)


async def record_failure(source, weight: int = 1):
    """记录失败, 支持权重 (CF 失败权重 2×, 更快触发降频/熔断).

    v3.5: 新增 weight 参数, CF 特定失败传入 weight=2 加速响应.
    """

    def _sync():
        conn = get_connection()
        try:
            now = datetime.now().isoformat()
            conn.execute(
                """INSERT INTO daily_updates_circuit_breaker
                   (source, consecutive_failures, last_failure_time, is_open, open_until)
                   VALUES (?, ?, ?, 0, NULL)
                   ON CONFLICT(source) DO UPDATE SET
                   consecutive_failures = consecutive_failures + ?, last_failure_time = ?""",
                (source, weight, now, weight, now),
            )
            conn.commit()
            cur = conn.execute(
                "SELECT consecutive_failures FROM daily_updates_circuit_breaker WHERE source=?",
                (source,),
            )
            row = cur.fetchone()
            if row:
                # 连续失败 3 次 → 熔断打开
                if row[0] >= 3:
                    open_until = (datetime.now() + timedelta(minutes=max(30,get_settings().cooldown_minutes))).isoformat()
                    conn.execute(
                        "UPDATE daily_updates_circuit_breaker SET is_open=1, open_until=? WHERE source=?",
                        (open_until, source),
                    )
                    conn.commit()
                    logger.warning(
                        "source {} failed {} times, circuit open 30min", source, row[0]
                    )
        finally:
            conn.close()

    await asyncio.to_thread(_sync)


async def record_cf_failure(source):
    """v3.5: CF 特定失败 — 2× 权重加速降频/熔断.

    interactive Turnstile 无法被自动解决时, 继续重试只会浪费资源,
    应更快速触发降频和熔断.
    """
    logger.warning(
        "source {} hit Cloudflare block (interactive Turnstile?), fast-tracking cooldown",
        source,
    )
    await record_failure(source, weight=2)


async def record_success(source):
    def _sync():
        conn = get_connection()
        try:
            conn.execute(
                """INSERT INTO daily_updates_circuit_breaker
                   (source, consecutive_failures, is_open, open_until)
                   VALUES (?, 0, 0, NULL)
                   ON CONFLICT(source) DO UPDATE SET
                   consecutive_failures=0, is_open=0, open_until=NULL""",
                (source,),
            )
            conn.commit()
        finally:
            conn.close()

    await asyncio.to_thread(_sync)


async def fetch_source_with_circuit_breaker(source, full_refresh=False):
    if LOCKS[source].locked(): return
    async with LOCKS[source]:
        stats = dict(
            state="采集中", count=0, new=0, last=STATUS.get(source, {}).get("last", "")
        )
        STATUS[source] = stats
        try:
            if source.startswith(("apkpure","apkcombo")) and not bridge.session and (bridge.paired.exists() or source in ("apkpure_intl","apkcombo_new")):
                stats.update(state="等待扩展",warning="打开 Chrome 并完成配对")
                return
            if await is_circuit_open(source):
                stats.update(
                    state="暂停重试",
                    warning="冷却中，结束后等待下一个排查时段",
                )
                return
            items = await collect(source, stats, full_refresh)
            existing = await asyncio.to_thread(_load_existing_packages,source)
            fresh = sum(r["package_name"] not in existing for r in items)
            if items:
                if full_refresh and not stats.get("warning") and not source.startswith(("apkpure","apkcombo")):
                    await save_updates(source, items)
                else:
                    await save_incremental(source, items)
            logger.info("{} {} 原始 {} 合并 {} 新增 {}",source,stats.get("method"),stats.get("raw",len(items)),len(items),fresh)
            if re.search("403|429|验证|受限|拒绝",stats.get("warning") or ""):
                for peer in SOURCES:
                    if peer.split("_")[0]==source.split("_")[0]:
                        await record_failure(peer,weight=3)
            else:
                await record_success(source)
            stats.update(
                state=(
                    "部分成功"
                    if stats.get("warning")
                    else ("成功" if fresh else "无新增")
                ),
                new=fresh,
                last=datetime.now().strftime("%m-%d %H:%M:%S"),
            )
        except Exception as e:
            stats.update(state="失败", warning=str(e)[:160])
            logger.error("采集失败 {} {}", source, e)
            if isinstance(e,PermissionError) or re.search("403|429|验证|受限|拒绝",str(e)):
                for peer in SOURCES:
                    if peer.split("_")[0]==source.split("_")[0]:
                        await record_failure(peer,weight=3)
            else:await record_failure(source)
        finally:
            set_last_modified(datetime.now(timezone.utc))


async def update_once(full_refresh=False, sources=None):
    targets = dict.fromkeys(s for s in (sources or SOURCES) if s in SOURCES)
    for index,source in enumerate(targets):
        if index:
            await asyncio.sleep(max(10,get_settings().page_gap))
        await fetch_source_with_circuit_breaker(source,full_refresh)


next_check = None
wake = asyncio.Event()


async def auto_update():
    from backend.cron.fixed import ZONE,claim
    now=datetime.now(ZONE)
    if not await asyncio.to_thread(claim,'lists',now) or not get_settings().auto_collect:
        return
    token=bridge.automatic.set(True)
    try:
        start=asyncio.get_running_loop().time()
        stopped=set()
        for index,src in enumerate(SOURCES):
            if index:await asyncio.sleep(max(10,get_settings().page_gap))
            if not get_settings().auto_collect or asyncio.get_running_loop().time()-start>=300:
                break
            family=src.split('_')[0]
            if family in stopped:continue
            await fetch_source_with_circuit_breaker(src)
            if STATUS.get(src,{}).get('state') in ('失败','暂停重试','部分成功'):
                stopped.add(family)
    finally:bridge.automatic.reset(token)


async def run_periodic_updates():
    from backend.cron.fixed import ZONE,next_time
    global next_check
    while True:
        wake.clear()
        next_check=next_time(datetime.now(ZONE)) if get_settings().auto_collect else None
        try:await auto_update()
        except Exception:logger.exception("定时刷新失败")
        try:await asyncio.wait_for(wake.wait(),15)
        except asyncio.TimeoutError:pass
