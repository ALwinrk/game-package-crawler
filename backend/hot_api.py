"""Loopback-only dashboard and low-priority monitor."""

import asyncio
import re
import time
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException, Request
from bs4 import BeautifulSoup

from backend import hot, hot_sync, artwork, hot_queue as queue
from backend.config import get_settings
from backend.cron.fixed import ZONE, claim, TIMES, RESERVE_TIMES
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


@router.post("/workbooks/import")
async def upload_workbook(request: Request, scope:str="recent"):
    from urllib.parse import unquote
    filename=unquote(request.headers.get("x-workbook",""))
    import tempfile
    if not filename.lower().endswith(".xlsx") or len(filename)>255 or "/" in filename or chr(92) in filename or scope not in ("all","recent"):
        raise HTTPException(400,"请选择 .xlsx 工作簿")
    if hot_sync.status["busy"] or hot_sync.wake.is_set():
        raise HTTPException(409,"已有同步任务")
    hot_sync.status.update(busy=True,total=0,completed=0,failed=[],scope="",latest="",message="正在读取本地 Excel")
    try:
        with tempfile.SpooledTemporaryFile(max_size=8*1024**2) as stream:
            async for chunk in request.stream():
                if stream.tell()+len(chunk)>128*1024**2:
                    raise HTTPException(413,"工作簿超过 128 MB")
                stream.write(chunk)
            stream.seek(0)
            return await asyncio.to_thread(hot_sync.import_book,stream,filename,scope)
    except HTTPException:
        hot_sync.status.update(message="导入中止")
        raise
    except Exception as exc:
        msg=str(exc) if str(exc) in ("未找到有效日期分表","文件早于已记录的最新日期，未覆盖数据","近 30 天没有日期分表，请选择全部日期","解压后工作簿过大") else "无法读取文件，请检查是否为有效且未加密的 XLSX"
        hot_sync.status.update(message=msg)
        raise HTTPException(400,msg)
    finally:
        hot_sync.status.update(busy=False)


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
            PARTITION BY {identity} ORDER BY day DESC,n DESC,pending DESC,id) AS rn FROM games WHERE {where})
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
            v["cached"]=bool(r["pkg"] and get_settings().icon_cache_mb and artwork.cached(artwork.path(r["pkg"])))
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
                 AND NOT EXISTS(SELECT 1 FROM entries WHERE alias=? AND pkg!='')""",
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


def record(rows, infos, states, checkpoint="", source="remote"):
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
        confirmed=False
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
                confirmed |= state not in ("未确认","区服待核对")
                if state == "可安装":
                    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
                    c.execute("UPDATE games SET launched=? WHERE id=?", (stamp, i))
                    hot.alert(c, i, "预约可安装", region + " · 首次发现 " + stamp)
                else:
                    problem = region + " " + state
            else:
                valid = [hot.observe(c, i, s, v, vc) for s, v, vc in infos]
                confirmed |= any(valid)
                if not any(valid):
                    problem = "无有效版本，等待后续排查"
            c.execute(
                """UPDATE games SET checked=?,due=?,problem=?,icon=coalesce(nullif(icon,''),?) WHERE id=?""",
                (now, now + hot.interval(row), problem, icon[0] if icon else None, i),
            )
        if checkpoint:
            queue.mark(c,checkpoint,source if confirmed else "unknown")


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


_task=None
_command=""
_changed=asyncio.Event()


def recent(rows):
    if any(x["res"] for x in rows):return []
    start=datetime.now(ZONE).replace(hour=0,minute=0,second=0,microsecond=0).timestamp()
    return [("列表 "+s,v,vc) for s,v,vc in get_connection().execute(
        """SELECT source,version_name,version_code FROM daily_updates
           WHERE package_name=? AND fetched_at>=datetime(?,'unixepoch') ORDER BY fetched_at""",
        (rows[0]["pkg"],int(start))) if v and hot.is_plausible_version(v)
        and re.fullmatch(r"\d+(?:\.\d+){0,5}(?:[-+a-zA-Z][\w.-]*)?",v)
        and not re.fullmatch(r"20\d{2}-\d{1,2}-\d{1,2}",v)]


async def worker(auto,single=False):
    global running,message,_changed
    _changed=asyncio.Event()
    final="interrupted"
    message="任务中断，进度已保存"
    try:
        while True:
            if _command or (auto and not get_settings().hot_auto):
                final="stopped" if _command=="stop" else "paused"
                message="已停止" if final=="stopped" else "已暂停，可继续"
                break
            pkg,rows=await asyncio.to_thread(queue.next_item)
            if not pkg:
                final,message="done","本轮排查完成"
                break
            if not rows:
                await asyncio.to_thread(queue.skip,pkg)
                continue
            local=[] if single else await asyncio.to_thread(recent,rows)
            if local:
                await asyncio.to_thread(record,rows,local,{},pkg,"local")
            else:
                wait=await asyncio.to_thread(queue.permission,auto,max(30,get_settings().detail_gap))
                if wait:
                    message=f"间隔保护，约 {wait} 秒后继续"
                    try:await asyncio.wait_for(_changed.wait(),min(wait,5))
                    except asyncio.TimeoutError:pass
                    continue
                if _command:continue
                message="正在排查 "+rows[0]["name"]
                try:
                    infos,states=await scan(rows)
                except PermissionError:
                    await asyncio.to_thread(cooldown,int(time.time())+max(60,get_settings().cooldown_minutes)*60)
                    final,message="blocked","访问受限，已冷却并保留断点"
                    break
                await asyncio.to_thread(record,rows,infos,states,pkg,"remote")
    except asyncio.CancelledError:
        message="服务退出，已保存断点"
        raise
    except Exception as exc:
        message="读取异常 "+type(exc).__name__+"，已保留断点"
    finally:
        try:
            if _command=="stop":final,message="stopped","已停止"
            elif _command=="pause" and final not in ("done","blocked"):
                final,message="paused","已暂停，可继续"
            await asyncio.to_thread(queue.state,final,message)
        finally:running=False


async def standalone(i):
    """Check one package while a suspended full job retains its cursor."""
    global message
    with hot.db() as c:
        selected=c.execute(f"SELECT pkg FROM games WHERE id=? AND {queue.ACTIVE}",(i,)).fetchone()
        if not selected or not hot.PKG.fullmatch(selected[0].strip()):return "所选游戏不可排查"
        pkg=selected[0].strip().lower()
        rows=[dict(r) for r in c.execute(f"SELECT * FROM games WHERE lower(trim(pkg))=? AND {queue.ACTIVE} ORDER BY res DESC,id",(pkg,))]
        pending=c.execute("SELECT 1 FROM hot_tasks WHERE pkg=? AND done=''",(pkg,)).fetchone()
    wait=await asyncio.to_thread(queue.permission,False,max(30,get_settings().detail_gap))
    if wait:return f"间隔保护，请在 {wait} 秒后再试"
    message="单款排查中 · "+rows[0]["name"]
    try:
        infos,states=await scan(rows)
        await asyncio.to_thread(record,rows,infos,states,pkg if pending else "","remote")
        message="单款排查完成，原队列已保留"
    except PermissionError:
        await asyncio.to_thread(cooldown,int(time.time())+max(60,get_settings().cooldown_minutes)*60)
        message="访问受限，已冷却并保留断点"
    except Exception as exc:
        message="单款读取异常 "+type(exc).__name__
    return message


async def start(mode,ids=None,audience=3):
    global running,message,last_start,_command,_task
    if running:
        if mode=="auto" and not _command and get_settings().hot_auto:
            note=await asyncio.to_thread(queue.prepare,mode,None,audience,True)
            if not note:return "已合并至当前自动队列"
        return "已有排查或图标补全任务"
    if mode=="auto" and not get_settings().hot_auto:return "本轮排查 0 个包名"
    running=True
    launched=False
    try:
        if await asyncio.to_thread(cooldown)>time.time():return "站点冷却中，暂不能排查"
        if hot_sync.status["busy"]:return "表格同步中，请稍后再试"
        if mode=="single" and ids and len(ids)==1 and (await asyncio.to_thread(queue.status)).get("state") in ("paused","interrupted","blocked"):
            return await standalone(ids[0])
        if mode not in ("resume","single"):
            await asyncio.to_thread(match_local)
        note=await asyncio.to_thread(queue.prepare,mode,ids,audience)
        if note:return note
        job=await asyncio.to_thread(queue.status)
        _command=""
        _changed.clear()
        last_start=time.monotonic()
        message="任务已启动"
        _task=asyncio.create_task(worker(job["mode"]=="auto",job["mode"]=="single"))
        launched=True
        return message
    finally:
        if not launched:running=False


async def batch(manual=False):
    note=await start("all" if manual else "auto")
    if note=="任务已启动":
        await _task
        return message
    return note


@router.post("/schedule/job")
async def job(action:str,ids:list[int]):
    global _command
    if action in ("all","page","single","resume"):
        if action=="resume" and not get_settings().hot_auto and (await asyncio.to_thread(queue.status)).get("mode")=="auto":
            return {"message":"请先开启自动排查，或停止旧任务后手动排查"}
        return {"message":await start(action,ids)}
    if action not in ("pause","stop"):raise HTTPException(400)
    if running:
        if not _task or _task.done():return {"message":"其他任务执行中"}
        _command=action
        _changed.set()
        return {"message":"当前请求结束后生效"}
    if (await asyncio.to_thread(queue.status)).get("state") in queue.OPEN:
        await asyncio.to_thread(queue.state,"stopped" if action=="stop" else "paused","已停止" if action=="stop" else "已暂停")
    return {"message":"任务状态已更新"}


@router.get("/schedule")
def schedule():
    cfg=get_settings()
    return dict(job=queue.status(),hot=cfg.hot_auto,lists=cfg.auto_collect,running=running,message=message,times=TIMES,reserve_times=RESERVE_TIMES)


@router.post("/schedule/control")
async def toggle(group:str,enabled:bool):
    if group not in ("hot","lists"):raise HTTPException(400)
    from backend.cron.update_tracker import wake
    get_settings().update({"hot_auto" if group=="hot" else "auto_collect":enabled})
    wake.set()
    return schedule()


@router.post("/schedule/check")
async def check():
    return {"message":await start("all")}


async def monitor():
    sent=None
    while True:
        try:
            now=datetime.now(ZONE)
            slot=now.strftime("%H:%M")
            audience=0
            if slot in RESERVE_TIMES and await asyncio.to_thread(claim,"reserve",now):audience|=1
            if slot in TIMES and await asyncio.to_thread(claim,"hot",now):audience|=2
            if audience and get_settings().hot_auto:
                # Let the 10:10 sheet import finish before reading the local roster.
                if now.strftime("%H:%M")==TIMES[0]:
                    await asyncio.sleep(16)
                    for _ in range(30):
                        if not hot_sync.status["busy"] or not get_settings().hot_auto:break
                        await asyncio.sleep(2)
                if get_settings().hot_auto:await start("auto",audience=audience)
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
            if not hot.PKG.fullmatch(pkg) or artwork.cached(p) or p.with_suffix(".attempt").exists() and time.time()-p.with_suffix(".attempt").stat().st_mtime<21600:continue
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
