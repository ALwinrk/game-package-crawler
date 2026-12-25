"""Public mobile news feeds. No extension, sheet requests or writes to games."""

import asyncio
import re
import sys
import threading
from datetime import datetime, timezone, timedelta
from urllib.parse import urljoin, urlsplit
import aiohttp
from bs4 import BeautifulSoup
from fastapi import APIRouter, Depends
from loguru import logger
from backend import hot, hot_api
from backend.core.network import proxy_for, browser_proxy
from backend.core.http_client import get_chromium_executable

router = APIRouter(prefix="/api/news", dependencies=[Depends(hot_api.local)])
SITES = {
    "Pocket Gamer": "www.pocketgamer.com",
    "GameKee": "www.gamekee.com",
    "游戏基地": "news.gamebase.com.tw",
    "巴哈姆特 GNN": "gnn.gamer.com.tw",
    "Gematsu": "www.gematsu.com",
}
ZONE = timezone(timedelta(hours=8))
HOURS = (9, 11, 13, 15, 17)
busy = False


def slot(now):
    if not 900 <= now.hour * 100 + now.minute <= 1830:
        return ""
    return f"{now:%Y%m%d}-{max(h for h in HOURS if h<=now.hour):02}"


def key(name):
    return re.sub(r"[\W_]+", "", hot.norm(name).casefold())


def classify(title):
    zh = re.search("《([^》]+)》", title)
    if zh:
        name = zh[1]
    else:
        parts = re.split(
            r"\s+(?:is now|out now|is out|is available|will launch|launches|launching|has launched|announced|opens|starts|begins|enters|pre-registration|coming to|releases|arrives|lands|goes live|gets a release date)\b",
            title,
            1,
            flags=re.I,
        )
        if len(parts) < 2:
            return
        name = re.split(
            r"\s+(?:sees|lets you|brings|invites you|takes you|offers|puts you)\s+",
            parts[0],
            maxsplit=1,
            flags=re.I,
        )[0].rstrip(", ")
    if not key(name) or len(name) > 100:
        return
    if re.search(
        r"召喚活動|登場|更新|聯動|联动|新角色|新服開放|新賽季|DLC|\bupdate\b|collab",
        title,
        re.I,
    ):
        return
    if re.search(r"預約|预约|预注册|預先註冊|事前登錄|pre-?regist", title, re.I):
        state = "预约"
    elif re.search(
        r"測試|封測|公測|公测|测试|beta|soft launch|early access", title, re.I
    ):
        state = "测试"
    elif re.search(
        r"預計|預定|预计|即將|即将|將於|will launch|launches (on|in|this|next|\d|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)|coming to|release date",
        title,
        re.I,
    ):
        state = "即将上线"
    elif re.search(
        r"今日上[線线]|已上[線线]|正式上[線线]|正式推出|今日推出|正式开服|正式開服|現已推出|now (available|out|live)|out now|has launched|launches today|goes live today",
        title,
        re.I,
    ):
        state = "上线报道"
    elif re.search(r"首次公開|正式公開|首度曝光|新作|首次公布|announced", title, re.I):
        state = "首次公开"
    else:
        return
    return name, state


SELECTORS = [
    "a:has(h2)",
    "a.news-item",
    'a[href*="/news/detail/"]',
    'h1 a[href*="detail.php"]',
    'a[href*="gematsu.com/20"]',
]


def parse(site, html):
    soup = BeautifulSoup(html, "lxml")
    host = SITES[site]
    seen = set()
    result = []
    for a in soup.select(SELECTORS[list(SITES).index(site)]):
        url = urljoin("https://" + host + "/", a.get("href", ""))
        if urlsplit(url).hostname != host or not url.startswith("https://"):
            continue
        tag = a.select_one("h2,h3,.title") or a
        title = (
            " ".join(tag.stripped_strings)
            if site != "GameKee"
            else next(a.stripped_strings, "")
        )
        if len(title) < 6 or url in seen:
            continue
        seen.add(url)
        if site == "巴哈姆特 GNN" and not a.parent.select_one(".platform-mobile"):
            continue
        if site in ("Gematsu", "游戏基地") and not re.search(
            "Android|iOS|mobile|手機|手遊|雙平台",
            title + " " + a.parent.get_text(" ", strip=True)[:110],
            re.I,
        ):
            continue
        event = classify(title)
        if event:
            result.append((*event, title[:300], url))
    return len(seen), result


async def direct(client, site):
    url = "https://" + SITES[site] + "/"
    async with client.get(url, proxy=proxy_for(url)) as r:
        r.raise_for_status()
        data = bytearray()
        async for chunk in r.content.iter_chunked(65536):
            data.extend(chunk)
            if len(data) > 3000000:
                raise ValueError("页面过大")
        return await asyncio.to_thread(parse, site, data.decode("utf8", "replace"))


def render(sites):
    from playwright.sync_api import sync_playwright

    results = {}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            executable_path=get_chromium_executable(), headless=True, timeout=20000
        )
        try:
            for site in sites:
                url = "https://" + SITES[site] + "/"
                page = browser.new_page(
                    proxy=browser_proxy(url), service_workers="block"
                )
                try:
                    page.route(
                        "**/*",
                        lambda route: (
                            route.abort()
                            if route.request.resource_type in ("image", "media", "font")
                            else route.continue_()
                        ),
                    )
                    page.goto(url, wait_until="commit", timeout=20000)
                    page.locator(SELECTORS[list(SITES).index(site)]).nth(2).wait_for(
                        state="attached", timeout=30000
                    )
                    results[site] = parse(site, page.content())
                except Exception as exc:
                    results[site] = type(exc).__name__
                finally:
                    page.close()
        finally:
            browser.close()
    return results


async def collect():
    report = {}
    retry = {}
    async with aiohttp.ClientSession(
        connector=aiohttp.TCPConnector(limit=3), timeout=aiohttp.ClientTimeout(total=15)
    ) as client:

        async def one(site):
            try:
                count, events = await direct(client, site)
                if count >= 3:
                    report[site] = ("HTTP", count, events, "")
                else:
                    retry[site] = f"列表仅 {count} 条"
            except aiohttp.ClientResponseError as exc:
                if exc.status in (401, 403, 429):
                    report[site] = ("HTTP", 0, [], f"访问受限 {exc.status}")
                else:
                    retry[site] = f"HTTP {exc.status}"
            except Exception as exc:
                retry[site] = type(exc).__name__

        await asyncio.gather(*(one(s) for s in SITES))
    if retry:
        try:
            rendered = await asyncio.to_thread(render, retry)
        except Exception as exc:
            rendered = dict.fromkeys(retry, type(exc).__name__)
        for site, reason in retry.items():
            item = rendered[site]
            if isinstance(item, tuple) and item[0] >= 3:
                report[site] = ("Playwright", *item, "")
            else:
                report[site] = (
                    "Playwright",
                    0,
                    [],
                    reason + " / " + (item if isinstance(item, str) else "列表不完整"),
                )
    return report


def init():
    with hot.db() as c:
        c.executescript("""
  CREATE TABLE IF NOT EXISTS news_runs(id INTEGER PRIMARY KEY,stamp TEXT,site TEXT,mode TEXT,total INTEGER,error TEXT,slot TEXT);
  CREATE INDEX IF NOT EXISTS news_slot ON news_runs(slot);
  CREATE TABLE IF NOT EXISTS news_events(id INTEGER PRIMARY KEY,k TEXT,name TEXT,state TEXT,stamp TEXT,title TEXT,site TEXT,url TEXT,matched TEXT,pkg TEXT,notice TEXT,UNIQUE(k,state));
  CREATE TABLE IF NOT EXISTS news_sources(event INTEGER,site TEXT,url TEXT,PRIMARY KEY(event,site));
  """)


def save(report, when, period):
    stamp = when.strftime("%Y-%m-%d %H:%M")
    alerts = []
    with hot.db() as c:
        known = {
            r[0]
            for r in c.execute("SELECT DISTINCT site FROM news_runs WHERE error=''")
        }
        reserved = None
        for site, (mode, total, rows, error) in report.items():
            c.execute(
                "INSERT INTO news_runs VALUES(NULL,?,?,?,?,?,?)",
                (stamp, site, mode, total, error, period),
            )
            for name, state, title, url in rows:
                k = key(name)
                previous = {
                    r[0]
                    for r in c.execute("SELECT state FROM news_events WHERE k=?", (k,))
                }
                if state in previous:
                    c.execute(
                        "INSERT OR IGNORE INTO news_sources SELECT id,?,? FROM news_events WHERE k=? AND state=?",
                        (site, url, k, state),
                    )
                    continue
                if reserved is None:
                    reserved = {
                        key(r["k"]): r
                        for r in c.execute(
                            "SELECT k,name,pkg FROM games WHERE res=1 AND paused=0"
                        )
                    }
                match = reserved.get(k)
                notice = ""
                if site in known:
                    if state == "上线报道" and (match or "预约" in previous):
                        notice = "预约转上线报道"
                    elif not previous and not match:
                        notice = "发现新游"
                if notice:
                    alerts.append(notice + " · " + name)
                row = c.execute(
                    "INSERT INTO news_events VALUES(NULL,?,?,?,?,?,?,?,?,?,?)",
                    (
                        k,
                        name,
                        state,
                        stamp,
                        title,
                        site,
                        url,
                        match["name"] if match else "",
                        match["pkg"] if match else "",
                        notice,
                    ),
                )
                c.execute(
                    "INSERT INTO news_sources VALUES(?,?,?)", (row.lastrowid, site, url)
                )
        c.execute(
            "DELETE FROM news_runs WHERE id <= (SELECT max(id)-2500 FROM news_runs)"
        )
    return alerts


def popup(alerts):
    if alerts and sys.platform == "win32":
        import ctypes

        text = "\n".join(alerts[:8]) + f"\n共 {len(alerts)} 条，请到手游资讯核实来源。"
        threading.Thread(
            target=ctypes.windll.user32.MessageBoxW,
            args=(None, text, "手游资讯监控", 0x10040),
            daemon=True,
        ).start()


async def run(period=""):
    global busy
    if busy:
        return False
    busy = True
    try:
        result = await collect()
        alerts = await asyncio.to_thread(save, result, datetime.now(ZONE), period)
        popup(alerts)
        return True
    finally:
        busy = False


def done(period):
    with hot.db() as c:
        return bool(
            c.execute(
                "SELECT 1 FROM news_runs WHERE slot=? LIMIT 1", (period,)
            ).fetchone()
        )


async def monitor():
    await asyncio.to_thread(init)
    last = ""
    while True:
        try:
            period = slot(datetime.now(ZONE))
            if (
                period
                and period != last
                and (await asyncio.to_thread(done, period) or await run(period))
            ):
                last = period
        except Exception:
            logger.exception("资讯排查失败")
        await asyncio.sleep(60)


@router.post("/run")
async def manual():
    return {"started": await run()}


@router.get("")
def listing():
    with hot.db() as c:

        def rows(sql):
            return [dict(r) for r in c.execute(sql)]

        return dict(
            busy=busy,
            events=rows(
                """SELECT e.*, (SELECT group_concat(site,'、') FROM news_sources WHERE event=e.id) AS sources FROM news_events e ORDER BY id DESC LIMIT 200"""
            ),
            sites=rows(
                "SELECT * FROM news_runs WHERE id IN (SELECT max(id) FROM news_runs GROUP BY site)"
            ),
            errors=rows(
                "SELECT * FROM news_runs WHERE error!='' ORDER BY id DESC LIMIT 50"
            ),
        )
