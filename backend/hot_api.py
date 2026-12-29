"""Loopback-only dashboard and low-priority monitor."""

import asyncio
import re
import time
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException, Request
from bs4 import BeautifulSoup

from backend import hot, hot_sync, artwork
from backend.config import get_settings
from backend.cron.fixed import ZONE, claim, TIMES
from backend.core import bridge
from backend.db.database import get_connection


def local(request: Request):
    hosts = ("127.0.0.1:8000", "localhost:8000")
    if request.headers.get("host") not in hosts or request.headers.get("x-hot") != "1":
        raise HTTPException(403)
    if request.headers.get("origin") not in (None, *("http://" + h for h in hosts)):
        raise HTTPException(403)


router = APIRouter(prefix="/api/hot", dependencies=[Depends(local)])


@router.post("/sync")
async def sync(body: dict):
    if hot_sync.status["busy"]:
        raise HTTPException(409, "同步中")
    url = str(body.get("url", "")).strip()
    if url:
        if not hot_sync.URL.fullmatch(url):
            raise HTTPException(400, "仅支持 https://www.kdocs.cn/l/ 分享链接")
        if hot_sync.config.exists() and hot_sync.config.read_text().strip() != url:
            raise HTTPException(
                409, "更换文档请先备份并移走 data/hot.db 和 hot-url.txt"
            )
        hot_sync.config.write_text(url, encoding="utf8")
    hot_sync.wake.set()
    return {"ok": True}


@router.get("")
def listing(q: str = "", mode: str = "", page: int = 1):
    filters = {
        "pending": "pending=1",
        "reserve": "res=1 AND launched=''",
        "live": "launched!=''",
        "match": "pkg=''",
        "paused": "paused=1 OR low>=3",
        "active": "res=0 AND paused=0 AND low<3",
    }
    where = "(" + filters.get(mode, "1") + ")"
    args = []
    if q:
        where += " AND (instr(lower(name),lower(?)) OR instr(pkg,?))"
        args = [q[:180]] * 2
    with hot.db() as c:
        identity="coalesce(nullif(lower(trim(pkg)),''),'#'||id)"
        total=c.execute(f"SELECT count(DISTINCT {identity}) FROM games WHERE "+where,args).fetchone()[0]
        rows=c.execute(f"""WITH ranked AS (SELECT *,row_number() OVER(
            PARTITION BY {identity} ORDER BY pending DESC,n DESC,id) AS rn FROM games WHERE {where})
            SELECT * FROM ranked WHERE rn=1 ORDER BY pending DESC,n DESC,id LIMIT 50 OFFSET ?""",
            (*args,50*(max(1,min(page,100000))-1))).fetchall()
        items=[]
        icons={}
        pkgs=[r["pkg"].strip().lower() for r in rows if r["pkg"]]
        if pkgs and get_connection().execute("SELECT 1 FROM sqlite_master WHERE name='daily_updates'").fetchone():
            marks=','.join('?' for _ in pkgs)
            for pkg,icon in get_connection().execute(f"""SELECT lower(trim(package_name)),icon_url FROM daily_updates
                WHERE lower(trim(package_name)) IN ({marks}) AND icon_url LIKE 'https://%' ORDER BY fetched_at DESC""",pkgs):
                icons.setdefault(pkg,icon)
        for r in rows:
            v=dict(r)
            peers=members(c,r)
            ids=[x["id"] for x in peers]
            v["icon"]=next((x["icon"] for x in peers if x["icon"]),None) or icons.get(r["pkg"].strip().lower(),"")
            v["cached"]=bool(r["pkg"] and get_settings().icon_cache_mb and artwork.path(r["pkg"]).is_file())
            v["icon_error"]=artwork.failure(artwork.path(r["pkg"])) if r["pkg"] and not v["cached"] else ""
            marks=','.join('?' for _ in ids)
            v["versions"]=[dict(x) for x in c.execute(f"SELECT * FROM versions WHERE id IN ({marks})",ids)]
            v["events"]=[dict(x) for x in c.execute(f"SELECT * FROM alerts WHERE id IN ({marks}) ORDER BY seq DESC LIMIT 10",ids)]
            items.append(v)
        return dict(items=items, total=total, **summary(c))


def members(c,row):
    if not row["pkg"].strip():return [row]
    return c.execute("SELECT * FROM games WHERE lower(trim(pkg))=?",(row["pkg"].strip().lower(),)).fetchall()


def summary(c):
    return dict(
        pending=c.execute("SELECT count(DISTINCT coalesce(nullif(lower(trim(pkg)),''),'#'||id)) FROM games WHERE pending=1").fetchone()[0],
        seq=c.execute("SELECT ifnull(max(seq),0) FROM alerts").fetchone()[0],
        sheets=c.execute("SELECT count(*) FROM sheets").fetchone()[0],
        sync=hot_sync.status.copy(),
        report=hot_sync.latest(c),
    )


@router.get("/status")
def status():
    with hot.db() as c:
        return summary(c)


@router.post("/{i}")
def action(i: int, body: dict):
    op = body.get("op")
    with hot.db() as c:
        c.execute("BEGIN IMMEDIATE")
        row = c.execute("SELECT * FROM games WHERE id=?", (i,)).fetchone()
        if not row:
            raise HTTPException(404)
        if op == "match":
            p = str(body.get("pkg", "")).strip()
            if not hot.PKG.fullmatch(p) or len(p) > 200:
                raise HTTPException(400, "包名格式错误")
            if p != row["pkg"]:
                hot.reset(c, i)
            c.execute("UPDATE games SET manual=1,pkg=?,due=-1 WHERE id=?", (p, i))
        elif op == "done":
            if not all(hot.acknowledge(c,x["id"],int(body.get("seq",0))) for x in members(c,row)):
                raise HTTPException(409, "有新提醒，请刷新后确认")
        elif op == "track":
            c.execute("UPDATE games SET tracking=1,res=0,due=-1 WHERE id=?", (i,))
        elif op == "pause":
            c.executemany("UPDATE games SET paused=? WHERE id=?", [(1-row["paused"],x["id"]) for x in members(c,row)])
        elif op == "check":
            c.execute("UPDATE games SET due=-1 WHERE id=?", (i,))
        else:
            raise HTTPException(400)
    return {"ok": True}


def match_local():
    with hot.db() as c:
        if not c.execute("SELECT 1 FROM games WHERE pkg='' LIMIT 1").fetchone():
            return
    names = {}
    for r in get_connection().execute(
        "SELECT DISTINCT app_name,package_name FROM daily_updates WHERE app_name!=''"
    ):
        if hot.PKG.fullmatch(r[1]):
            names.setdefault(re.sub(r"\s+", "", hot.norm(r[0])).casefold(), set()).add(
                r[1]
            )
    with hot.db() as c:
        for k, pkgs in names.items():
            if len(pkgs) == 1:
                c.execute(
                    """UPDATE games SET pkg=? WHERE k=? AND pkg='' AND manual=0
                 AND NOT EXISTS(SELECT 1 FROM entries WHERE k=? AND pkg!='')""",
                    (next(iter(pkgs)), k, k),
                )


def launch_state(html, pkg):
    soup = BeautifulSoup(html, "html.parser")
    root = soup.select_one("main") or soup
    canonical = soup.select_one("link[rel=canonical]")
    if canonical and hot.package(canonical.get("href", "")) != pkg:
        return "区服待核对"
    if not root.select_one("h1"):
        return "未确认"
    labels = [
        e.get_text(" ", strip=True)
        for e in root.select("button,[role=button]")
        if not e.has_attr("disabled")
        and e.get("aria-disabled") != "true"
        and not e.find_parent(["aside", "footer", "nav"])
    ]
    if re.search(
        r"early access|open beta|closed beta|testing program",
        root.h1.get_text() + " " + " ".join(labels),
        re.I,
    ):
        return "测试中"
    if any(re.search(r"pre[- ]?register", s, re.I) for s in labels):
        return "预约中"
    if re.search(
        r"not available in your country|not available in your region",
        root.get_text(" ", strip=True),
        re.I,
    ):
        return "地区不可用"
    if canonical and any(x.lower() == "install" for x in labels):
        return "可安装"
    return "未确认"


def next_jobs(manual=False):
    with hot.db() as c:
        r = c.execute(
            """SELECT pkg FROM games WHERE paused=0 AND low<3 AND pkg!=''
            AND (res=0 OR launched='') AND (due<=? OR ?) ORDER BY checked,due,id LIMIT 1""",
            (time.time(),manual),
        ).fetchone()
        if not r:
            return []
        return [
            dict(x)
            for x in c.execute(
                """SELECT * FROM games WHERE pkg=? AND paused=0 AND low<3
                 AND (res=0 OR launched='')""",
                (r[0],),
            )
        ]


def record(rows, infos, states):
    now = int(time.time())
    icon = (
        get_connection()
        .execute(
            "SELECT icon_url FROM daily_updates WHERE package_name=? AND icon_url LIKE 'https://%' LIMIT 1",
            (rows[0]["pkg"],),
        )
        .fetchone()
    )
    with hot.db() as c:
        for row in rows:
            i = row["id"]
            current = c.execute("SELECT * FROM games WHERE id=?", (i,)).fetchone()
            if (
                not current
                or current["pkg"] != row["pkg"]
                or current["res"] != row["res"]
                or current["paused"]
            ):
                continue
            problem = ""
            if row["res"]:
                region, state = states.get(i, ("", "未确认"))
                if state == "可安装":
                    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
                    c.execute("UPDATE games SET launched=? WHERE id=?", (stamp, i))
                    hot.alert(c, i, "预约可安装", region + " · 首次发现 " + stamp)
                else:
                    problem = region + " " + state
            else:
                valid = [hot.observe(c, i, s, v, vc) for s, v, vc in infos]
                if not any(valid):
                    problem = "无有效版本，等待后续排查"
            c.execute(
                """UPDATE games SET checked=?,due=?,problem=?,icon=coalesce(nullif(icon,''),?) WHERE id=?""",
                (now, now + hot.interval(row), problem, icon[0] if icon else None, i),
            )


def local_versions(pkg):
    return [("列表 "+r[0],r[1],r[2]) for r in get_connection().execute(
        """SELECT source,version_name,version_code FROM daily_updates
        WHERE package_name=? AND version_name!='' AND fetched_at>=datetime('now','-24 hours')
        ORDER BY fetched_at ASC""",(pkg,))]


def save_parsed_icon(pkg,url):
    with hot.db() as c:
        c.execute("UPDATE games SET icon=? WHERE pkg=?",(url,pkg))


def store_icon(pkg,html):
    soup=BeautifulSoup(html,"html.parser")
    for el in soup.select('meta[property="og:image"], img[itemprop="image"], img[alt="Icon image"]'):
        url=el.get("content") or el.get("src","")
        if re.match(r"^https://[a-z0-9.-]+\.(googleusercontent\.com|ggpht\.com)/",url,re.I):
            with hot.db() as c:
                c.execute("UPDATE games SET icon=? WHERE pkg=?",(url,pkg))
            return


async def scan(rows):
    from backend.core.http_client import http_get
    from google_play_scraper.features.app import parse_dom
    pkg = rows[0]["pkg"]
    infos=await asyncio.to_thread(local_versions,pkg)
    states={}
    region=next((code for key,code in (("日服","jp"),("韩服","kr"),("台服","tw"),("港服","hk"),("东南亚","sg")) if key in rows[0]["name"]),"us")
    url=f"https://play.google.com/store/apps/details?id={pkg}&hl=en&gl={region}"
    status_code,html=await http_get(url)
    if status_code in (403,429) or "g-recaptcha" in html or "unusual traffic" in html.lower():
        raise PermissionError
    if status_code not in (200,404):raise ConnectionError
    if status_code==200:
        await asyncio.to_thread(store_icon,pkg,html)
        if any(r["res"] for r in rows):
            state=await asyncio.to_thread(launch_state,html,pkg)
            for r in rows:
                if r["res"] and r["name"]==rows[0]["name"]:
                    states[r["id"]]=(region.upper(),state)
        if any(not r["res"] for r in rows):
            try:
                data=await asyncio.to_thread(parse_dom,dom=html,app_id=pkg,url=url)
                if data.get("icon") and artwork.allowed(data["icon"]):
                    await asyncio.to_thread(save_parsed_icon,pkg,data["icon"])
                if data.get("version"):infos.append(("Google Play",data["version"],""))
            except Exception:pass
    return infos,states


running=False
message="等待排查"
last_start=0.0


def cooldown(until=0):
    with hot.db() as c:
        c.execute("CREATE TABLE IF NOT EXISTS hot_cooldown(id INTEGER PRIMARY KEY,until INTEGER)")
        if until:c.execute("INSERT OR REPLACE INTO hot_cooldown VALUES(1,?)",(until,))
        row=c.execute("SELECT until FROM hot_cooldown WHERE id=1").fetchone()
        return row[0] if row else 0


async def batch(manual=False):
    global running,message,last_start
    if running or time.monotonic()-last_start<60 and last_start:
        return "正在排查或距上轮不足一分钟"
    running=True
    count=0
    try:
        if await asyncio.to_thread(cooldown)>time.time():
            message="站点冷却中，已停止排查"
            return message
        if hot_sync.status["busy"]:
            message="表格同步中，本轮跳过"
            return message
        last_start=time.monotonic()
        await asyncio.to_thread(match_local)
        seen=set()
        for i in range(5):
            if i:await asyncio.sleep(max(15,get_settings().detail_gap))
            if not manual and not get_settings().hot_auto:break
            if time.monotonic()-last_start>240:break
            rows=await asyncio.to_thread(next_jobs,manual)
            if not rows or rows[0]["pkg"] in seen:break
            seen.add(rows[0]["pkg"])
            message=f"正在排查第 {i+1} 个包名"
            try:
                values=await scan(rows)
            except PermissionError:
                await asyncio.to_thread(cooldown,int(time.time())+max(60,get_settings().cooldown_minutes)*60)
                message="访问受限，已停查并冷却至少 60 分钟"
                return message
            except Exception:
                message="读取异常，本轮停止"
                return message
            await asyncio.to_thread(record,rows,*values)
            count+=1
        message=f"本轮排查 {count} 个包名"
        return message
    finally:
        running=False


@router.get("/schedule")
def schedule():
    cfg=get_settings()
    return dict(hot=cfg.hot_auto,lists=cfg.auto_collect,running=running,message=message,times=TIMES)


@router.post("/schedule/control")
async def toggle(group:str,enabled:bool):
    if group not in ("hot","lists"):raise HTTPException(400)
    from backend.cron.update_tracker import wake
    get_settings().update({"hot_auto" if group=="hot" else "auto_collect":enabled})
    wake.set()
    return schedule()


@router.post("/schedule/check")
async def check():
    return {"message":await batch(True)}


async def monitor():
    sent=None
    while True:
        try:
            now=datetime.now(ZONE)
            if await asyncio.to_thread(claim,"hot",now) and get_settings().hot_auto:
                # Let the 10:10 sheet import finish before reading the local roster.
                if now.strftime("%H:%M")==TIMES[0]:
                    await asyncio.sleep(16)
                    for _ in range(30):
                        if not hot_sync.status["busy"] or not get_settings().hot_auto:break
                        await asyncio.sleep(2)
                if get_settings().hot_auto:await batch()
            if bridge.session:
                info=await asyncio.to_thread(status)
                key=(bridge.session,info["seq"],info["pending"])
                if sent!=key:
                    await bridge.session.send_json(dict(hot=True,seq=info["seq"],pending=info["pending"]))
                    sent=key
        except Exception as exc:
            from loguru import logger
            logger.warning("热游检测异常 {}",type(exc).__name__)
        await asyncio.sleep(10)


def fill_targets(ids):
    with hot.db() as c:
        result={}
        for i in ids[:50]:
            row=c.execute("SELECT * FROM games WHERE id=? AND paused=0",(i,)).fetchone()
            if not row:continue
            pkg=(row["pkg"] or "").strip()
            p=artwork.path(pkg)
            if not hot.PKG.fullmatch(pkg) or p.is_file() or p.with_suffix(".attempt").exists() and time.time()-p.with_suffix(".attempt").stat().st_mtime<21600:continue
            result.setdefault(pkg.lower(),dict(row))
            if len(result)==5:break
        return list(result.values())


@router.post("/icons/fill")
async def fill_icons(ids:list[int]):
    global running,last_start,message
    if running or (last_start and time.monotonic()-last_start<60):
        raise HTTPException(409,"正在排查或距上轮不足一分钟")
    if not get_settings().icon_cache_mb:
        raise HTTPException(409,"请先开启图标缓存")
    running=True
    saved=details=0
    reason=""
    try:
        rows=await asyncio.to_thread(fill_targets,ids)
        if rows:last_start=time.monotonic()
        for row in rows:
            pkg=row["pkg"].strip()
            message=f"图标补全中 · 已缓存 {saved} 款"
            if await artwork.load(pkg):
                saved+=1
                continue
            if await asyncio.to_thread(cooldown)>time.time():
                reason="商店冷却中"
                break
            if details:await asyncio.sleep(max(15,get_settings().detail_gap))
            marker=artwork.path(pkg).with_suffix(".attempt")
            marker.parent.mkdir(parents=True,exist_ok=True)
            marker.touch()
            details+=1
            try:
                await scan([dict(row,pkg=pkg)])
            except PermissionError:
                await asyncio.to_thread(cooldown,int(time.time())+max(360,get_settings().cooldown_minutes)*60)
                reason="商店受限，停止并冷却"
                break
            except Exception:
                reason="商店连接异常，已停止"
                break
            if await artwork.load(pkg,manual=True):
                saved+=1
            else:
                await asyncio.to_thread(artwork.remember,artwork.path(pkg),"未取得有效图片，6 小时后可重试")
        message=f"本批缓存 {saved} 款 · 商店请求 {details} 次 "+(reason or ("" if rows else "没有可补全的包名"))
        return {"message":message}
    finally:
        running=False
