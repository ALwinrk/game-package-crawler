"""Public mobile news feeds. No extension, sheet requests or writes to games."""

import asyncio
import re
import sys
import threading
from datetime import datetime, timezone, timedelta
from urllib.parse import urljoin, urlsplit
import json

from fastapi import APIRouter, Depends, Request
from loguru import logger
from backend import hot, hot_api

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


from functools import lru_cache
try:
    from opencc import OpenCC
    simplify = OpenCC("t2s").convert
except ImportError:
    def simplify(text):
        return text.translate(str.maketrans("銀奧維修國際預約時遊戲跡", "银奥维修国际预约时游戏迹"))


@lru_cache(maxsize=8192)
def key(name):
    text = simplify(hot.norm(name or "")).casefold()
    text = re.sub(r"\s*\([^()]{0,40}(?:上线|预约|公测|开服)\)$", "", text)
    label = re.sub(r"[\W_]+", "", text)
    # Explicit bilingual titles only. Never strip arbitrary subtitles or sequel numbers.
    return {"lostorder落世循迹":"lostorder", "restorychillrepairshop":"restory"}.get(label,label)


def reservations(c):
    result = {}
    for row in c.execute("SELECT k,name,pkg FROM games WHERE res=1 AND paused=0"):
        name = re.sub(r"(?:国际服|全球服|国服|日服|韩服|台服|美服)$","",key(row["name"]))
        result[name] = row if name not in result else None
    return {k:r for k,r in result.items() if r is not None}


def classify(title, summary=""):
    title = re.sub(
        r"^.+? in (.+?), now in soft launch",
        r"\1 enters soft launch",
        title,
        flags=re.I,
    )
    title = re.sub(
        r"^(.+?), now in soft launch", r"\1 enters soft launch", title, flags=re.I
    )
    title = re.sub(
        r"^(.+?) is (?:a|an) .+? that.s (?:out now|now available)",
        r"\1 is now available",
        title,
        flags=re.I,
    )
    title=re.sub(r"^(.+?) [‘'](?:Mobile )?Tech Alpha[’'] for Android set for (.+)$",r"\1 enters Android alpha test \2",title,flags=re.I)
    zh = re.search("《([^》]+)》", title)
    if zh:
        name = zh[1]
    else:
        parts = re.split(
            r"\s+(?:now available|is now|out now|sees|lets you|brings|invites you|takes you|offers|puts you|comes to|debuts|hits|is coming|is set to|is out|is available|will launch|launches|launching|has launched|announced|opens|starts|begins|enters|pre-registration|coming to|releases|arrives|lands|goes live|gets a release date)\b",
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
        r"booster pack|pre-orders|new season|limited-time|聖誕|圣诞|周年|週年|活動|活动|召喚活動|登場|更新|聯動|联动|新角色|新服開放|新賽季|DLC|\bupdate\b|collab",
        title,
        re.I,
    ):
        return
    signal = title.replace("《" + name + "》", "")
    if not re.search(
        r"預約|预约|预注册|事前|註冊|首测|首測|测[试試]|測試|公測|公测|封測|封测|上[線线]|推出|开服|開服|定档|定檔|正式亮相|首曝|新游|新作|launch|available|out now|pre-?reg|beta|early access|arrives on|coming to",
        signal,
        re.I,
    ):
        signal += " " + summary[:420]
    if re.search(
        r"預約|预约|预注册|預先註冊|事前登錄|pre-?regist|預註冊|事前登[陆録]",
        signal,
        re.I,
    ):
        state = "预约"
    elif re.search(
        r"alpha test|首测|首測|封测|CBT|OBT|试玩招募|測試|封測|公測|公测|测试|beta|soft launch|early access",
        signal,
        re.I,
    ):
        state = "测试"
    elif re.search(
        r"(?:預計|預定|预定|预计|即將|即将|將於|将于|20[2-9]\d年).{0,36}(?:上[線线]|推出|發行|发行|开服)|定[檔档]|will launch|launches (on|in|this|next|\d|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)|coming to|release date",
        signal,
        re.I,
    ):
        state = "即将上线"
    elif re.search(
        r"(?:於|在)(?:日本|韓國|韩国|台港澳|全球|海外).{0,6}推出|arrives on (?:ios|android)|available now|今日上[線线]|已上[線线]|正式上[線线]|正式推出|今日推出|正式开服|正式開服|現已推出|now (available|out|live)|out now|has launched|launches today|goes live today",
        signal,
        re.I,
    ):
        state = "上线报道"
    elif re.search(
        r"正式公開|正式公开|首曝|新游|新遊|正式亮相|首次公開|正式公開|首度曝光|新作|首次公布|announced",
        signal,
        re.I,
    ):
        state = "首次公开"
    else:
        return
    return name, state


async def collect(selected=None):
    from backend.news_feed import scan

    return await scan(selected)


def init():
    with hot.db() as c:
        c.executescript("""
  CREATE TABLE IF NOT EXISTS news_guard(site TEXT PRIMARY KEY,paused INTEGER DEFAULT 0,strikes INTEGER DEFAULT 0,until INTEGER DEFAULT 0);
  CREATE TABLE IF NOT EXISTS news_runs(id INTEGER PRIMARY KEY,stamp TEXT,site TEXT,mode TEXT,total INTEGER,error TEXT,slot TEXT);
  CREATE INDEX IF NOT EXISTS news_slot ON news_runs(slot);
  CREATE TABLE IF NOT EXISTS news_events(id INTEGER PRIMARY KEY,k TEXT,name TEXT,state TEXT,stamp TEXT,title TEXT,site TEXT,url TEXT,matched TEXT,pkg TEXT,notice TEXT,UNIQUE(k,state));
  CREATE TABLE IF NOT EXISTS news_pending(url TEXT PRIMARY KEY,article TEXT,tries INTEGER,quiet INTEGER);
  CREATE TABLE IF NOT EXISTS news_cache(url TEXT PRIMARY KEY, fingerprint TEXT, checked TEXT);
  CREATE INDEX IF NOT EXISTS news_age ON news_cache(checked);
  CREATE TABLE IF NOT EXISTS news_dest(k TEXT PRIMARY KEY,play TEXT,official TEXT);
  CREATE TABLE IF NOT EXISTS news_scope(event INTEGER PRIMARY KEY, platform TEXT, region TEXT, game TEXT);
  CREATE INDEX IF NOT EXISTS news_game ON news_scope(game);
  CREATE TABLE IF NOT EXISTS news_stats(run INTEGER PRIMARY KEY, summary TEXT);
  CREATE TABLE IF NOT EXISTS news_sources(event INTEGER,site TEXT,url TEXT,PRIMARY KEY(event,site));
  """)


def packages(c):
    found={}
    for name,pkg in c.execute("SELECT name,pkg FROM games WHERE pkg!='' UNION ALL SELECT name,pkg FROM news_events WHERE pkg!=''"):
        if hot.PKG.fullmatch(pkg.strip()):
            found.setdefault(key(name),set()).add(pkg.strip())
    from backend.db.database import get_connection
    db = get_connection()
    if {"app_name","package_name"} <= {r[1] for r in db.execute("pragma table_info(daily_updates)")}:
        for name,pkg in db.execute("SELECT DISTINCT app_name,package_name FROM daily_updates WHERE app_name IS NOT NULL"):
            if name and pkg and hot.PKG.fullmatch(pkg.strip()):
                found.setdefault(key(name),set()).add(pkg.strip())
    return {k:next(iter(v)) for k,v in found.items() if k and len(v)==1}


def grouped(c):
    from backend.news_feed import scopes
    lookup=packages(c)
    games={}
    reserved=reservations(c)
    for r in c.execute("""SELECT e.*,s.platform,s.region,d.play,d.official FROM news_events e LEFT JOIN news_dest d ON d.k=e.k
        LEFT JOIN news_scope s ON s.event=e.id ORDER BY e.id DESC"""):
        name=key(r["name"])
        pkg=(r["pkg"] or lookup.get(name,"")).strip()
        platforms={r["platform"]}
        if r["platform"] in (None,"未知"):
            platforms={p for p,_ in scopes(r["title"],"")}
            if pkg:platforms.add("Android")
        elif r["platform"] in ("Android","PC") and re.search(r"\bPC\b|电脑版|電腦版|Android|安卓",r["title"],re.I):
            platforms.update(p for p,_ in scopes(r["title"],""))
        platforms &= {"Android","PC"}
        if not platforms:continue
        identity=pkg.lower() or "#"+name
        if identity not in games:
            if len(games)>=200:continue
            games[identity]=dict(dict(r),pkg=pkg,platforms=set(),regions={},sites={},links={})
        item=games[identity]
        match=reserved.get(name)
        if match and not item["matched"] and (not pkg or not match["pkg"] or match["pkg"].lower()==pkg.lower()):
            item["matched"]=match["name"]
        item["platforms"].update(platforms)
        if r["region"] and r["region"]!="未知":item["regions"][r["region"]]=1
        for field in ("notice","matched","play","official"):
            item[field]=item[field] or r[field]
        for site,url in c.execute("SELECT site,url FROM news_sources WHERE event=?",(r["id"],)):
            item["sites"][site]=1
            item["links"][url]=site
    pkgs=[g["pkg"].lower() for g in games.values() if g["pkg"]]
    icons={}
    if pkgs:
        marks=",".join("?" for _ in pkgs)
        for pkg,url in c.execute(f"SELECT lower(trim(pkg)),icon FROM games WHERE lower(trim(pkg)) IN ({marks}) AND icon LIKE 'https://%' ORDER BY checked DESC",pkgs):
            icons.setdefault(pkg,url)
        if len(icons)<len(pkgs):
            from backend.db.database import get_connection
            db=get_connection()
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='daily_updates'").fetchone():
                for pkg,url in db.execute(f"SELECT lower(trim(package_name)),icon_url FROM daily_updates WHERE lower(trim(package_name)) IN ({marks}) AND icon_url LIKE 'https://%' ORDER BY fetched_at DESC",pkgs):
                    icons.setdefault(pkg,url)
    for item in games.values():
        pkg=item["pkg"]
        item["icon"]=icons.get(pkg.lower(),"")
        item["cached"]=bool(pkg and hot_api.get_settings().icon_cache_mb and hot_api.artwork.cached(hot_api.artwork.path(pkg)))
        item["lookup"]="https://play.google.com/store/apps/details?id="+pkg if hot.PKG.fullmatch(pkg) and "Android" in item["platforms"] and not item["play"] else ""
        platforms=item.pop("platforms")
        item["platform"]="、".join(label for p,label in (("Android","安卓"),("PC","PC")) if p in platforms)
        item["region"]="、".join(item.pop("regions")) or "未知"
        item["sources"]="、".join(item.pop("sites"))
    return list(games.values())


def save(report, when, period):
    stamp = when.strftime("%Y-%m-%d %H:%M")
    alerts = []
    with hot.db() as c:
        known = {
            r[0] for r in c.execute("SELECT DISTINCT site FROM news_runs WHERE total>0 AND mode!='本地 HTML'")
        }
        reserved = None
        lookup=packages(c)
        notified=set()
        for _,_,entries,_ in report.values():
            for entry in entries:
                if len(entry)>6 and entry[6]:
                    label=key(entry[0])
                    pkg=entry[6].strip()
                    if lookup.setdefault(label,pkg)!=pkg:lookup[label]=""
        for site, (mode, total, rows, error) in report.items():
            run_id = c.execute(
                "INSERT INTO news_runs VALUES(NULL,?,?,?,?,?,?)",
                (stamp, site, mode, total, error, period),
            )
            from backend.news_feed import limited
            if limited(error):
                c.execute("""INSERT INTO news_guard(site,strikes,until) VALUES(?,1,?)
                    ON CONFLICT(site) DO UPDATE SET strikes=strikes+1,
                    until=CASE WHEN strikes>=1 THEN ? ELSE excluded.until END""",
                    (site,int(when.timestamp())+21600,int(when.timestamp())+86400))
            elif total and mode!="本地 HTML":
                c.execute("UPDATE news_guard SET strikes=0,until=0 WHERE site=?",(site,))
            stats = getattr(report, "stats", {}).get(site, {})
            hits=set()
            added=set()
            for name, state, title, url, *scope in rows:
                platform,region=scope[:2] or ("未知","未知")
                game=key(name)
                pkg=(scope[2] if len(scope)>2 else "") or lookup.get(game,"")
                if platform=="未知" and pkg:platform="Android"
                if platform not in ("Android","PC"):continue
                identity=pkg.lower() or "#"+game
                hits.add(identity)
                k = (
                    "|".join([identity if pkg else game, platform, region])
                )
                if url in getattr(report,"destinations",{}):
                    play,official=report.destinations[url]
                    c.execute("""INSERT INTO news_dest VALUES(?,?,?) ON CONFLICT(k) DO UPDATE SET
                        play=coalesce(nullif(excluded.play,''),play),official=coalesce(nullif(excluded.official,''),official)""",(k,play,official))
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
                    reserved = reservations(c)
                match = reserved.get(game)
                if pkg:
                    match=next((r for r in reserved.values() if r["pkg"].lower()==pkg.lower()),match)
                    if match and match["pkg"] and match["pkg"].lower()!=pkg.lower():match=None
                reserved_before = c.execute(
                    "SELECT 1 FROM news_events WHERE k=? AND state='预约' UNION ALL SELECT 1 FROM news_scope s JOIN news_events e ON e.id=s.event WHERE s.game=? AND e.state='预约' AND (s.region IN (?, '全球','未知') OR ?='未知') AND (s.platform IN (?, '未知') OR ?='未知') LIMIT 1",
                    (game, game, region, region, platform, platform),
                ).fetchone()
                notice = ""
                if (
                    site in known
                    and not stats.get("baseline")
                    and url not in getattr(report, "quiet", set())
                ):
                    if state == "上线报道" and (match or reserved_before):
                        notice = "预约转上线报道"
                    elif not previous and not match:
                        notice = "发现新游"
                if notice and identity not in notified:
                    notified.add(identity)
                    alerts.append(
                        notice
                        + " · "
                        + name
                    )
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
                        pkg,
                        notice,
                    ),
                )
                c.execute(
                    "INSERT INTO news_sources VALUES(?,?,?)", (row.lastrowid, site, url)
                )
                added.add(identity)
                c.execute(
                    "INSERT INTO news_scope VALUES(?,?,?,?)",
                    (row.lastrowid, platform, region, game),
                )
            stats.update(hits=len(hits),inserted=len(added))
            c.execute(
                "INSERT INTO news_stats VALUES(?,?)",
                (run_id.lastrowid, json.dumps(stats)),
            )
        c.executemany(
            "DELETE FROM news_pending WHERE url=?",
            [(u,) for u in getattr(report, "resolved", set())],
        )
        c.executemany(
            "INSERT OR REPLACE INTO news_pending VALUES(?,?,?,?)",
            getattr(report, "pending", []),
        )
        c.executemany(
            "INSERT OR REPLACE INTO news_cache VALUES(?,?,?)",
            [(url, fp, stamp) for url, fp in getattr(report, "cache", {}).items()],
        )
        c.execute(
            "DELETE FROM news_cache WHERE checked<?",
            ((when - timedelta(days=45)).strftime("%Y-%m-%d"),),
        )
        c.execute(
            "DELETE FROM news_runs WHERE id <= (SELECT max(id)-2500 FROM news_runs)"
        )
        c.execute("DELETE FROM news_stats WHERE run < (SELECT min(id) FROM news_runs)")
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


def controls(c):
    now=datetime.now(ZONE).timestamp()
    result={site:dict(paused=False,until="",last_ok="") for site in SITES}
    for site,paused,until in c.execute("SELECT site,paused,until FROM news_guard"):
        if site in result:
            result[site].update(paused=bool(paused),until=datetime.fromtimestamp(until,ZONE).strftime("%m-%d %H:%M") if until>now else "")
    for site,stamp in c.execute("SELECT site,max(stamp) FROM news_runs WHERE total>0 AND mode!='本地 HTML' GROUP BY site"):
        if site in result:result[site]["last_ok"]=stamp
    return result


def enabled(site):
    with hot.db() as c:
        return [s for s,v in controls(c).items() if (not site or s==site) and not v["paused"] and not v["until"]]


async def run(period="",site=""):
    global busy
    if busy:
        return False
    busy = True
    try:
        active=await asyncio.to_thread(enabled,site)
        if not active:return bool(period)
        result = await collect() if len(active)==len(SITES) else await collect(active)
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
async def manual(site:str=""):
    return {"started": await run(site=site)}


@router.post("/pause")
def pause(site:str,paused:bool):
    if site not in SITES or busy:return {"ok":False}
    with hot.db() as c:
        c.execute("INSERT INTO news_guard(site,paused) VALUES(?,?) ON CONFLICT(site) DO UPDATE SET paused=excluded.paused",(site,int(paused)))
    return {"ok":True}


@router.get("")
def listing():
    with hot.db() as c:

        def rows(sql):
            return [dict(r) for r in c.execute(sql)]

        control=controls(c)
        return dict(
            controls=control,
            busy=busy,
            events=grouped(c),
            sites=[
                {**r, **json.loads(r["summary"] or "{}")}
                for r in rows(
                    "SELECT * FROM news_runs LEFT JOIN news_stats ON run=id WHERE id IN (SELECT max(id) FROM news_runs GROUP BY site)"
                )
            ],
            errors=rows(
                "SELECT * FROM news_runs WHERE error!='' ORDER BY id DESC LIMIT 50"
            ),
        )

@router.post("/import")
async def import_page(request: Request):
    global busy
    from fastapi import HTTPException
    from backend.news_feed import offline,Report
    if busy:raise HTTPException(409,"正在排查")
    busy=True
    try:
        raw=bytearray()
        async for part in request.stream():
            if len(raw)+len(part)>4_000_000:raise HTTPException(413,"单页上限 4 MB")
            raw.extend(part)
        try:
            site,articles,events=await asyncio.to_thread(offline,raw.decode("utf-8-sig"))
        except (ValueError,UnicodeError):
            raise HTTPException(400,"无法识别列表，请选择四站手游专栏保存的 HTML")
        report=Report()
        report[site]=("本地 HTML",len(articles),events,"")
        report.quiet.update(a.url for a in articles)
        report.stats[site]=dict(pages=1,details=0,stop="离线导入",baseline=True)
        await asyncio.to_thread(save,report,datetime.now(ZONE),"")
        candidates={e[3]:e[2] for e in events if e[4]=="未知"}
        return dict(site=site,count=len(articles),candidates=candidates,**report.stats[site])
    finally:
        busy=False
