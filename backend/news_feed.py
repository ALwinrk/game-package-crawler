"""Bounded, incremental public news collection. One browser per scan at most."""

import asyncio
import hashlib
import json
import re
from dataclasses import dataclass, asdict
from urllib.parse import parse_qs, urljoin, urlsplit, urldefrag
from concurrent.futures import ThreadPoolExecutor
import aiohttp
from bs4 import BeautifulSoup
from backend import hot, news_html
from backend.news import SITES, classify
from backend.core.network import proxy_for, browser_proxy
from backend.core.http_client import get_chromium_executable

PG, GK, GB, GNN, GM = SITES
FEEDS = {
    PG: ("/news/?page={}", "a:has(h2)", 100),
    GK: ("/news", 'a.item[href*=".html"],a.news-item', 60),
    GB: ("/news/newslist?type=mobile&page={}", '.newsListWords a[href*="/news/detail/"]:not(.intro)', 60),
    GNN: (
        "/?k=4",
        '.GN-lbox2D a[href*="detail.php"],.GN-lbox2F a[href*="detail.php"]',
        100,
    ),
    GM: ("/platforms/mobile/page/{}", 'main article h2 a[href],main article h3 a[href]', 45),
}
MOBILE = r"(?<![A-Za-z])PC(?![A-Za-z])|Steam|Windows|電腦版|电脑版|Android|\biOS\b|mobile|手機|手遊|手游|安卓|雙平台|App Store|Google Play"
DETAIL = r"CBT|OBT|tech alpha|首测|首測|招募|正式公開|正式公开|专访|專訪|新游|新遊|新作|首曝|亮相|推出|上[線线]|測試|测试|預約|预约|launch|release|coming|brings|sees|arrives|debuts|available|out now|announced|pre-reg|beta|interview"
IGNORE = r"週年|周年|更新|聯動|联动|活動|活动|賽季|赛季|collab|\bupdate\b|shutdown|shutting down|DLC|expansion"
REGIONS = {
    "港澳台": "港澳台|台港澳|臺港澳|台服|台灣|臺灣|Taiwan",
    "日本": r"日本|日服|日版|\bJapan\b",
    "韩国": r"韓國|韩国|韓服|韩服|\bKorea\b",
    "全球": "全球|worldwide|globally",
    "国际服": "國際服|国际服|國際版|国际版",
    "中国大陆": "国服|國服|中国大陆|中國大陸",
    "北美": "北美|North America",
    "美国": "美國|美国|United States|\\bUSA\\b",
    "东南亚": "東南亞|东南亚|Southeast Asia",
    "欧洲": "欧洲|歐洲|Europe",
    "加拿大": "加拿大|Canada",
    "澳大利亚": "澳洲|澳大利亚|Australia",
    "英国": "United Kingdom|英国|英國",
    "新西兰": "New Zealand|新西兰",
    "菲律宾": "菲律賓|菲律宾|Philippines",
}


def scopes(title, body):
    def find(patterns):
        for source in (title, body[:450]):
            values = [
                label
                for label, pattern in patterns.items()
                if re.search(pattern, source, re.I)
            ]
            if values:
                return values
        return ["未知"]

    platforms = find(
        {
            "Android": "Android|安卓|Google Play|雙平台|双平台",
            "PC":r"(?<![A-Za-z])PC(?![A-Za-z])|Windows|Steam|電腦版|电脑版|端游|端遊",
            "iOS": r"\biOS\b|iPhone|App Store|雙平台|双平台",
        }
    )
    if re.search(r"Android|安卓|Google Play",body[:450],re.I) and "Android" not in platforms:
        platforms=[p for p in platforms if p!="未知"]+["Android"]
    if re.search(r"(?<![A-Za-z])PC(?![A-Za-z])|Windows|Steam",body[:450],re.I) and "PC" not in platforms:
        platforms=[p for p in platforms if p!="未知"]+["PC"]
    regions = find(REGIONS)
    return [(p, r) for p in platforms for r in regions]


@dataclass
class Article:
    url: str
    title: str
    summary: str
    mobile: bool

    @property
    def fp(self):
        return hashlib.sha256((self.title + "|" + self.summary).encode()).hexdigest()[
            :24
        ]


def extract(site, html, section=True):
    if site!=PG:
        return [Article(*r) for r in news_html.parse(SITES[site],html)]
    soup = BeautifulSoup(html, "lxml")
    host = SITES[site]
    out = {}
    for a in soup.select(FEEDS[site][1]):
        url = urldefrag(urljoin("https://" + host + "/", a.get("href", "")))[0]
        if urlsplit(url).netloc != host or not url.startswith("https://") or url in out:
            continue
        tag = a.select_one("h2,h3,.title") or a
        title = " ".join(tag.stripped_strings)
        if len(title) < 6:
            continue
        parent = a.parent
        summary = (
            parent.find_next_sibling("p") if site == GNN else a.select_one(".desc,p")
        )
        summary = summary.get_text(" ", strip=True)[:500] if summary else ""
        mobile = site in (PG, GK) or (site in (GB, GM) and section)
        if site == GNN:
            mobile = bool(parent.select_one(".platform-mobile"))
        mobile = mobile or bool(re.search(MOBILE, title + " " + summary, re.I))
        out[url] = Article(url, title, summary, mobile)
    return list(out.values())


SOFT = "https://www.pocketgamer.com/best-games/soft-launch-mobile-games/"


def soft_list(html):
    out = []
    for h in BeautifulSoup(html, "lxml").select(".body-copy h3"):
        info = h.find_next_sibling()
        if (
            not info
            or info.name != "ul"
            or not re.search("Platforms?:", info.text, re.I)
        ):
            continue
        name = h.get_text(strip=True)
        if not name:
            continue
        # Stable per-game key within a roundup. Keep the source clickable.
        out.append(
            Article(
                SOFT + "#" + hashlib.sha256(name.encode()).hexdigest()[:16],
                name + " enters soft launch",
                info.get_text(" ", strip=True),
                True,
            )
        )
    return out


def detail_data(html):
    soup=BeautifulSoup(html,"lxml")
    root=soup.select_one("article,.entry-content,.article-content,.news-content,main") or soup
    packages={hot.package(a["href"]) for a in root.select("a[href]")} - {""}
    pkg=next(iter(packages)) if len(packages)==1 else ""
    play=official=""
    for a in root.select("a[href]"):
        href=a["href"].strip()
        try:
            u=urlsplit(href)
            if u.scheme!="https" or not u.hostname or u.username or len(href)>1500:continue
            if u.hostname=="play.google.com" and u.path=="/store/apps/details" and pkg and hot.package(href)==pkg:
                play="https://play.google.com/store/apps/details?id="+pkg
            label=" ".join([a.get_text(" ",strip=True),a.get("title",""),a.get("aria-label","")])
            if len(packages)<=1 and re.search(r"官方網站|官方网站|官方站点|官網|官网|公式サイト|official (?:web ?site|home ?page)",label,re.I) and not re.search(r"(^|\.)(x\.com|twitter\.com|youtube\.com|youtu\.be|facebook\.com|instagram\.com|discord\.gg|discord\.com|play\.google\.com|apps\.apple\.com|steampowered\.com)$", u.hostname) and u.hostname not in SITES.values() and not hot.package(href):
                official=official or href
        except ValueError:continue
    return body_text(html),pkg,play,official


def body_text(html):
    soup = BeautifulSoup(html, "lxml")
    root = (
        soup.select_one(
            ".GN-lbox3,.entry-content,.article-content,.news-content,article,main"
        )
        or soup
    )
    meta = soup.select_one('meta[property="og:description"],meta[name="description"]')
    return (
        (meta.get("content", "") if meta else "")
        + " "
        + " ".join(p.get_text(" ", strip=True) for p in root.select("p")[:7])
    )[:1600].strip()


async def get(client, url):
    async with client.get(url, proxy=proxy_for(url), allow_redirects=False) as response:
        if response.status != 200:
            raise ValueError("HTTP " + str(response.status))
        data = bytearray()
        async for part in response.content.iter_chunked(65536):
            data.extend(part)
            if len(data) > 3000000:
                raise ValueError("页面超过3MB")
        return data.decode("utf8", "replace")


class Renderer:
    browser = None
    pw = None

    def close(self):
        try:
            if self.browser:
                self.browser.close()
        finally:
            if self.pw:
                self.pw.stop()

    def read(self, site, url, history, stats):
        from playwright.sync_api import sync_playwright

        stats["stage"]="启动 Chromium"
        if self.browser and not self.browser.is_connected():
            self.browser=None
        if not self.browser:
            if not self.pw:
                self.pw = sync_playwright().start()
            self.browser = self.pw.chromium.launch(
                executable_path=get_chromium_executable(), timeout=20000
            )
        stats["stage"]="创建页面"
        options={"service_workers":"block"}
        proxy=browser_proxy(url)
        if proxy:options["proxy"]=proxy
        page = self.browser.new_page(**options)
        try:
            page.route(
                "**/*",
                lambda route: (
                    route.abort()
                    if route.request.resource_type in ("font", "media", "image")
                    else route.continue_()
                ),
            )
            stats["stage"]="加载页面"
            response=page.goto(url, wait_until="commit", timeout=18000)
            if response and response.status in (401,403,429):
                raise ValueError(f"HTTP {response.status}")
            _, sel, cap = FEEDS[site]
            stats["stage"]="等待列表"
            links = page.locator(sel)
            links.nth(4).wait_for(state="attached", timeout=35000)
            if site==GB:
                number=parse_qs(urlsplit(url).query).get("page",["1"])[0]
                current=page.locator(".pagination .is_acted")
                if current.count() and current.first.inner_text().strip()!=number:
                    old=links.first.get_attribute("href")
                    stats["stage"]="动态翻页"
                    page.locator(".pagination .page-item").filter(has_text=re.compile("^"+re.escape(number)+"$")).first.click(timeout=5000)
                    page.wait_for_function("([sel,old])=>{const a=document.querySelector(sel);return !!a && a.getAttribute('href')!==old}",arg=[sel,old],timeout=10000)
            for step in range(3):
                rows = extract(site, page.content())
                if (
                    site not in (GK, GNN)
                    or len(rows) >= cap
                    or settled(rows, history)
                    or step == 2
                ):
                    return rows
                n = links.count()
                try:
                    if site == GK:
                        links.last.scroll_into_view_if_needed(timeout=4000)
                    else:
                        page.locator(".GN-lbox2G .btn-more").click(timeout=5000)
                    links.nth(n).wait_for(state="attached", timeout=10000)
                    stats["pages"] += 1
                except Exception:
                    stats["issues"].append("动态加载未增加内容")
                    return rows
        finally:
            page.close()


def settled(rows, history):
    return len(rows) >= 8 and all(history.get(a.url) == a.fp for a in rows[-8:])


def cache():
    with hot.db() as c:
        return dict(c.execute("SELECT url,fingerprint FROM news_cache")), [
            (Article(**json.loads(a)), tries, quiet)
            for a, tries, quiet in c.execute(
                "SELECT article,tries,quiet FROM news_pending ORDER BY tries,rowid"
            )
        ]


class Report(dict):
    def __init__(self):
        super().__init__()
        self.stats = {}
        self.cache = {}
        self.destinations = {}
        self.pending = []
        self.resolved = set()
        self.quiet = set()


def issue(e):
    import socket
    if isinstance(e,(aiohttp.ClientProxyConnectionError,aiohttp.ClientHttpProxyError)):return "代理连接失败"
    if isinstance(e,aiohttp.ClientSSLError):return "TLS 证书或握手失败"
    if isinstance(e,aiohttp.ClientConnectorError):
        cause=e.os_error
        if isinstance(cause,socket.gaierror):return f"DNS 解析失败 ({cause.errno})"
        return f"连接失败 {type(cause).__name__} ({cause.errno})"
    if type(e).__name__=="TimeoutError":return "等待超时 TimeoutError"
    if isinstance(e,asyncio.TimeoutError):return "连接超时 TimeoutError"
    if "Executable doesn't exist" in str(e):return "浏览器文件缺失"
    if "Target page, context or browser has been closed" in str(e):return "浏览器异常退出"
    if "proxy" in str(e).lower():return "代理配置或连接异常"
    code=re.search(r"net::ERR_[A-Z_]+",str(e))
    if code:return code.group()

    return str(e)[:50] if isinstance(e, ValueError) else type(e).__name__


def limited(text):
    return any(x in text for x in ("HTTP 401","HTTP 403","HTTP 429"))


RSS={GNN:"https://gnn.gamer.com.tw/rss_utf8.xml",GM:"https://www.gematsu.com/feed"}


def subscription_sites():
    with hot.db() as c:
        return {s for s in RSS if c.execute(
            """SELECT 1 FROM news_guard WHERE site=? AND strikes>0
            UNION ALL SELECT 1 FROM news_runs WHERE site=? AND mode='RSS' LIMIT 1""",(s,s)).fetchone()}


def rss_articles(site,text):
    from lxml import etree
    if re.search(r"<!DOCTYPE|<!ENTITY",text,re.I):raise ValueError("订阅格式无效")
    tree=etree.fromstring(text.encode("utf8"),etree.XMLParser(resolve_entities=False,no_network=True,load_dtd=False,encoding="utf-8"))
    result={}
    for node in tree.xpath("//*[local-name()='item' or local-name()='entry']"):
        def field(tag):
            return "".join(node.xpath("./*[local-name()=$tag]//text()",tag=tag)).strip()
        url=field("link") or next(iter(node.xpath("./*[local-name()='link']/@href")),"")
        link=urlsplit(urljoin(RSS[site],url))
        if link.netloc!=SITES[site] or link.scheme not in ("http","https"):continue
        if site==GNN:
            ident=parse_qs(link.query).get("sn",[""])[0]
            if not ident.isdigit() or not link.path.endswith("/detail.php"):continue
            url="https://"+SITES[site]+"/detail.php?sn="+ident
        else:
            if not re.match(r"^/20[0-9]{2}/[0-9]{2}/[^/]+",link.path):continue
            url="https://"+SITES[site]+link.path
        title=field("title")
        if not title:continue
        body=field("encoded") or field("description") or field("summary") or field("content")
        summary=BeautifulSoup(body,"html.parser").get_text(" ",strip=True)[:5000]+" "+field("category")
        result[url]=Article(url,title,summary,bool(re.search(MOBILE,title+" "+summary,re.I)))
    return result


async def scan(selected=None):
    history, backlog = await asyncio.to_thread(cache)
    subscriptions=await asyncio.to_thread(subscription_sites)
    report = Report()
    renderer = Renderer()
    loop = asyncio.get_running_loop()
    detail_slots = asyncio.Semaphore(2)
    with ThreadPoolExecutor(max_workers=1) as worker:
        async with aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(limit=3, limit_per_host=2, resolver=aiohttp.ThreadedResolver(), ttl_dns_cache=300),
            timeout=aiohttp.ClientTimeout(total=18),
        ) as client:

            async def one(site):
                path, _, cap = FEEDS[site]
                root = "https://" + SITES[site]
                stats = report.stats[site] = dict(
                    pages=0,
                    mobile=0,
                    fresh=0,
                    details=0,
                    hits=0,
                    issues=[],
                    stop="列表结束",
                    baseline=not any(u.startswith(root + "/") for u in history),
                )
                issues = stats["issues"]
                found = {}
                modes = {"HTTP"}
                events = []
                stopped=False

                def stop_on(exc):
                    nonlocal stopped
                    if limited(issue(exc)) or isinstance(exc,(aiohttp.ClientConnectionError,aiohttp.ClientHttpProxyError,asyncio.TimeoutError)):
                        stopped=True
                        stats["stop"]="访问受限" if limited(issue(exc)) else "网络异常"
                        from backend.core.network import select
                        try:stats["route"]=select(root)[1]
                        except Exception:pass

                try:
                    if site == PG:
                        try:
                            soft = await asyncio.to_thread(
                                soft_list, await get(client, SOFT)
                            )
                            if not soft:
                                issues.append("试运营栏目未读取")
                            for a in soft[:30]:
                                found[a.url] = a
                            stats["soft"] = len(found)
                        except Exception as exc:
                            stop_on(exc)
                            issues.append("试运营 " + issue(exc))
                    if site in subscriptions:
                        modes={"RSS"}
                        stats["stop"]="订阅最新条目（非完整专栏）"
                        try:
                            xml=await get(client,RSS[site])
                            found=await asyncio.to_thread(rss_articles,site,xml)
                            if found:stats["pages"]=1
                            else:issues.append("订阅未识别到新闻条目")
                        except Exception as exc:
                            stop_on(exc)
                            issues.append("订阅读取失败 "+issue(exc))
                    for i in (() if site in subscriptions else range(1, 5)):
                        if stopped:break
                        url = root + path.format(i)
                        if site == PG and i == 1:
                            url = root + "/news/"
                        rows = []
                        reason = ""
                        try:
                            html = await get(client, url)
                            rows = await asyncio.to_thread(extract, site, html)
                        except Exception as exc:
                            stop_on(exc)
                            reason = issue(exc)
                        if stopped:
                            issues.append(f"第{i}页 {reason}")
                            break
                        if site==GB and rows and all(a.url in found for a in rows):
                            rows=[]
                        if len(rows) < 5 or (
                            site in (GNN, GK)
                            and len(rows) < cap
                            and not settled(rows, history)
                        ):
                            modes.add("渲染")
                            try:
                                extra = await loop.run_in_executor(
                                    worker, renderer.read, site, url, history, stats
                                )
                                if len(extra) > len(rows):
                                    rows = extra
                            except Exception as exc:
                                stop_on(exc)
                                issues.append(f"第{i}页 {reason or '静态列表不足'} · {stats.get('stage','渲染')} · {issue(exc)}")
                        if len(rows) < 5:
                            issues.append(f"第{i}页仅{len(rows)}条")
                        if not rows:
                            break
                        before = len(found)
                        for a in rows:
                            found.setdefault(a.url, a)
                            if len(found) >= cap:
                                break
                        if len(found) == before:
                            issues.append("分页重复")
                            break
                        stats["pages"] += 1
                        if settled(rows, history):
                            stats["stop"] = "命中历史"
                            break
                        if len(found) >= cap:
                            stats["stop"] = "达到上限"
                            break
                        if site in (GK, GNN):
                            break
                        if i == (4 if site == PG else 3):
                            stats["stop"] = "页数上限"
                            break
                    if (
                        not stopped and site == PG
                        and len(found) < cap
                        and stats["stop"] != "命中历史"
                    ):
                        try:
                            home = await asyncio.to_thread(
                                extract, site, await get(client, root + "/"), False
                            )
                            for a in home:
                                if len(found) >= cap:
                                    break
                                if a.mobile and re.search(DETAIL, a.title, re.I):
                                    found.setdefault(a.url, a)
                        except Exception as exc:
                            stop_on(exc)
                            issues.append("首页 " + issue(exc))
                    new = [a for a in found.values() if history.get(a.url) != a.fp]
                    stats["fresh"] = len(new)
                    stats["mobile"] = sum(any(p in ("Android","PC") for p,_ in scopes(a.title,a.summary)) for a in found.values())

                    pending = {
                        a.url: (a, tries, quiet)
                        for a, tries, quiet in backlog
                        if a.url.startswith(root + "/")
                    }
                    for article in new:
                        if article.url in pending:
                            pending.pop(article.url)
                            report.resolved.add(article.url)
                        report.cache[article.url] = article.fp

                    async def enrich(a):
                        async with detail_slots:
                            try:
                                text = await asyncio.to_thread(
                                    detail_data,
                                    await asyncio.wait_for(get(client, a.url), 10),
                                )
                                if len(text[0]) < 25 and not text[1]:
                                    raise ValueError("正文不足")
                                return text
                            except Exception as exc:
                                stop_on(exc)
                                issues.append("详情 " + issue(exc))
                                return None

                    candidates = [
                        a
                        for a in new
                        if "#" not in a.url and scopes(a.title,a.summary)!=[("iOS","未知")]
                        and re.search(DETAIL, a.title, re.I)
                        and not re.search(IGNORE, a.title, re.I)
                        and (
                            not a.mobile
                            or not classify(a.title, a.summary)
                            or scopes(a.title, a.summary) == [("未知", "未知")]
                        )
                    ]
                    candidates.sort(
                        key=lambda a: (not a.mobile, bool(classify(a.title, a.summary)))
                    )
                    if site in subscriptions:candidates=[]
                    for a in candidates:
                        pending[a.url] = (a, 0, stats["baseline"])
                    batch = (
                        candidates[:5]
                        + [a for a, _, _ in pending.values() if a not in candidates[:5]]
                    )[:8]
                    if site in subscriptions:batch=[]
                    bodies={}
                    for a in batch:
                        if stopped:break
                        bodies[a.url]=await enrich(a)
                    batch=batch[:len(bodies)]
                    stats["details"]=len(batch)
                    for a in batch:
                        _, tries, quiet = pending.pop(a.url)
                        report.resolved.add(a.url)
                        if quiet:
                            report.quiet.add(a.url)
                        if bodies[a.url] is None and tries < 1:
                            pending[a.url] = (a, tries + 1, quiet)
                    stats["waiting"] = len(pending)
                    report.pending.extend(
                        (a.url, json.dumps(asdict(a)), tries, int(quiet))
                        for a, tries, quiet in pending.values()
                    )
                    for a in new + [article for article in batch if article not in new]:
                        body,pkg,play,official = bodies.get(a.url) or ("","","","")
                        if play or official:report.destinations[a.url]=(play,official)
                        if (
                            site not in subscriptions and a.url in pending
                            and a.url not in bodies
                            and classify(a.title, a.summary) is None
                        ):
                            continue
                        context = a.summary + " " + body + (" Android" if pkg else "")
                        events.extend(detect(a,context,pkg))
                except Exception as exc:
                    issues.append(issue(exc))
                if not stats["pages"]:
                    if site not in subscriptions:issues.append("未读取专栏")
                if not found:
                    issues.append("未取得列表")
                report[site] = (
                    "+".join(sorted(modes)),
                    len(found),
                    events,
                    "、".join(dict.fromkeys(issues)),
                )

            try:
                await asyncio.gather(*(one(site) for site in (SITES if selected is None else selected)))
            finally:
                await loop.run_in_executor(worker, renderer.close)
    return report

def detect(a,context,pkg=""):
    if not a.mobile and not re.search(MOBILE,a.title+" "+context,re.I):return []
    info=classify(a.title,context)
    if not info or re.search(IGNORE,a.title,re.I):return []
    return [(*info,a.title[:300],a.url,platform,region,pkg)
            for platform,region in scopes(a.title,context) if platform!="iOS"]


def offline(text):
    host=news_html.identify(text)
    site=next(s for s,h in SITES.items() if h==host)
    articles=extract(site,text)
    if not articles:raise ValueError("未找到资讯列表")
    events=[e for a in articles for e in detect(a,a.summary)]
    return site,articles,events
