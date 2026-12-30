"""Local package artwork. Image requests never initiate store lookups."""
import asyncio
import sqlite3
import base64
from backend.icon_store import IconStore, compact
import logging
logger=logging.getLogger(__name__)
from functools import lru_cache
import hashlib
import io
import re
import threading
import time
from urllib.parse import urlsplit, urljoin
import aiohttp
from fastapi import APIRouter, Request, HTTPException, Response
from PIL import Image
from backend import hot
from backend.config import get_settings
from backend.core.network import proxy_for
from backend.db.database import get_connection

router = APIRouter()
slots = asyncio.Semaphore(2)
locks = [asyncio.Lock() for _ in range(64)]
blocked = {}
domains = {"apkvision.org","apkcombo.com","apkpure.com","apkpure.net","winudf.com",
           "googleusercontent.com","ggpht.com"}


def path(pkg):
    return hot.DB.parent / "icons" / (hashlib.sha256(pkg.strip().lower().encode()).hexdigest()+".png")


_store_db=None


def current():
    db=_store_db
    return db if db and db.file.parent==hot.DB.parent else None


def migrate():
    global _store_db
    limit=get_settings().icon_cache_mb*1048576
    if not limit:return
    try:
        folder=hot.DB.parent/"icons"
        db=current()
        if not db:
            db=IconStore(hot.DB.parent/"icons.db")
            _store_db=db
        known=db.migrated()
        batch=[]
        for p in folder.glob("*.png"):
            if not re.fullmatch("[0-9a-f]{64}",p.stem):continue
            try:
                st=p.stat()
                if known.get(p.stem)==st.st_mtime_ns or p.stem in db.keys:continue
                if not valid_png(p,st.st_mtime_ns,st.st_size):continue
                batch.append((p.stem,compact(p.read_bytes()),st.st_mtime_ns))
            except (OSError,ValueError,Image.DecompressionBombError):continue
            if len(batch)>=32:
                db.save(batch,limit)
                batch=[]
        db.save(batch,limit)
        for p in folder.glob("*.err"):
            try:
                until=p.stat().st_mtime+21600
                if until>time.time() and p.stem not in db.keys and not db.error(p.stem):
                    db.error(p.stem,p.read_text(encoding="utf8")[:120],until)
            except (OSError,UnicodeError):continue
        # A pending Vision entry may since have gained a real package.
        conn=get_connection()
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='daily_updates'").fetchone():
            for pkg,detail in conn.execute("""SELECT DISTINCT package_name,detail_url FROM daily_updates
                WHERE source IN ('apkvision_new','apkvision_updated') AND package_name NOT LIKE '@%'"""):
                if detail and pkg and hot.PKG.fullmatch(pkg):
                    reuse_pending(pkg,detail)
    except (OSError,sqlite3.Error) as exc:
        logger.warning("图标迁移未完成，保留旧文件 %s",type(exc).__name__)


def reuse_pending(pkg,detail):
    db=current()
    if not db or not get_settings().icon_cache_mb:return
    key=path(pkg).stem
    prev=path(pending_key(detail)).stem
    if key not in db.keys and prev in db.keys:
        data=db.batch([prev]).get(prev)
        if data:db.save([(key,data,0)],get_settings().icon_cache_mb*1048576)


def mime(data):
    return "image/webp" if data.startswith(b"RIFF") else "image/png"


def allowed(url):
    try:
        u=urlsplit(url)
        return (u.scheme=="https" and not u.username and not u.password and u.port in (None,443)
                and bool(u.hostname) and not re.search(r"[\s\\]",url)
                and any(u.hostname==d or u.hostname.endswith("."+d) for d in domains))
    except ValueError:
        return False


def sources(pkg):
    with hot.db() as c:
        urls=[r[0] for r in c.execute("SELECT icon FROM games WHERE lower(trim(pkg))=? ORDER BY checked DESC",(pkg,))]
    db=get_connection()
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='daily_updates'").fetchone():
        urls.extend(r[0] for r in db.execute("SELECT icon_url FROM daily_updates WHERE lower(trim(package_name))=? ORDER BY fetched_at DESC",(pkg,)))
    clean=[]
    for raw in urls:
        url=(raw or "").strip()
        if url.startswith("//"):url="https:"+url
        if url.startswith("http://"):url="https://"+url[7:]
        if allowed(url) and not re.search(r"placeholder|transparent|blank\.|loading\.|spacer\.",urlsplit(url).path,re.I):
            clean.append(url)
    return sorted(dict.fromkeys(clean),key=lambda u:(
        blocked.get(urlsplit(u).hostname,0)>time.time(),
        urlsplit(u).hostname not in ("image-eo.winudf.com","play-lh.googleusercontent.com"),
        "apkcombo.com" in u))


def failure(p):
    db=current()
    if db:
        try:
            reason=db.error(p.stem)
            if reason:return reason
        except sqlite3.Error:pass
    marker=p.with_suffix(".err")
    try:
        if marker.stat().st_mtime>time.time()-21600:
            return marker.read_text(encoding="utf8")
    except OSError:
        pass
    return ""


def remember(p,reason):
    db=current()
    if db:
        try:
            db.error(p.stem,reason,time.time()+21600)
            return
        except sqlite3.Error:pass
    p.parent.mkdir(exist_ok=True,parents=True)
    p.with_suffix(".err").write_text(reason,encoding="utf8")


def decode(raw):
    with Image.open(io.BytesIO(raw),formats=["PNG","JPEG","WEBP","GIF","AVIF"]) as im:
        if min(im.size)<16 or max(im.size)>4096 or im.width*im.height>8000000:
            raise ValueError("size")
        im.thumbnail((144,144))
        out=io.BytesIO()
        im.convert("RGBA").save(out,"PNG")
        return out.getvalue()


_disk_lock=threading.Lock()
_usage={}


def store(p,data):
    db=current()
    if db and get_settings().icon_cache_mb:
        try:
            db.save([(p.stem,compact(data),0)],get_settings().icon_cache_mb*1048576)
            p.with_suffix(".err").unlink(missing_ok=True)
            return
        except (OSError,ValueError,sqlite3.Error):pass
    with _disk_lock:
        _store(p,data)


def _store(p,data):
    limit=get_settings().icon_cache_mb*1048576
    if not limit:
        return
    p.parent.mkdir(exist_ok=True,parents=True)
    # Recount after restart or when approaching the limit, not on every image.
    size=_usage.get(p.parent,limit)+len(data)
    if size>limit:
        files=[]
        for f in p.parent.glob("*.png"):
            try:
                info=f.stat()
                files.append((info.st_mtime,info.st_size,f))
            except FileNotFoundError:
                continue
        size=sum(n for _,n,_ in files)+len(data)
        for _,n,f in sorted(files):
            if size<=limit:break
            f.unlink(missing_ok=True)
            size-=n
    _usage[p.parent]=size
    tmp=p.with_suffix(".tmp")
    tmp.write_bytes(data)
    tmp.replace(p)
    p.with_suffix(".err").unlink(missing_ok=True)


async def fetch_image(url, redirects=1):
    host=urlsplit(url).hostname
    if blocked.get(host,0)>time.time():
        raise ValueError("站点冷却")
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
        async with session.get(url,proxy=proxy_for(url),allow_redirects=False) as r:
            if r.status in (403,429):
                blocked[host]=time.time()+21600
            if redirects and r.status in (301,302,303,307,308):
                target=urljoin(url,r.headers.get("Location",""))
                if target!=url and allowed(target):
                    r.release()
                    return await fetch_image(target,redirects-1)
            if r.status==200 and r.content_type=="text/html":
                blocked[host]=time.time()+21600
                raise ValueError("返回网页或验证页")
            if r.status!=200:
                raise ValueError(f"HTTP {r.status}")
            data=bytearray()
            async for part in r.content.iter_chunked(65536):
                data.extend(part)
                if len(data)>2097152:raise ValueError("图片过大")
    try:
        return await asyncio.to_thread(decode,data)
    except (OSError,ValueError,Image.DecompressionBombError):
        raise ValueError("图片无效或尺寸异常") from None


@lru_cache(maxsize=8192)
def valid_png(p,stamp,size):
    if not 0<size<=2097152:return False
    try:
        with Image.open(p,formats=["PNG"]) as im:
            if not (16<=min(im.size) and max(im.size)<=4096):return False
            im.load()
        return True
    except (OSError,ValueError,Image.DecompressionBombError):
        return False


def cached(p):
    db=current()
    if db and p.stem in db.keys:return True
    try:
        st=p.stat()
        return valid_png(p,st.st_mtime_ns,st.st_size)
    except OSError:
        return False


def describe(exc):
    if isinstance(exc,asyncio.TimeoutError):return "图片请求超时"
    if isinstance(exc,aiohttp.ClientError):return "图片服务器连接失败"
    if isinstance(exc,ValueError) and (str(exc).startswith("HTTP ") or str(exc) in
        ("站点冷却","图片过大","图片无效或尺寸异常","返回网页或验证页")):
        return str(exc)
    if isinstance(exc,OSError):return "本地缓存写入失败"
    return type(exc).__name__



@lru_cache(maxsize=128)
def small_png(p,stamp,size):
    return p.read_bytes()


def local_bytes(p):
    db=current()
    if db:
        try:
            data=db.batch([p.stem]).get(p.stem)
            if data:return data
        except sqlite3.Error:pass
    try:
        st=p.stat()
        key=(p,st.st_mtime_ns,st.st_size)
        if valid_png(*key):
            return small_png(*key) if st.st_size<=131072 else p.read_bytes()
    except OSError:
        pass
    return None


async def load(pkg,manual=False,known=None):
    pkg=pkg.strip().lower()
    p=path(pkg)
    lock=locks[int(p.stem[:2],16)%64]
    enabled=get_settings().icon_cache_mb
    # A slow network download in the same lock bucket must not block disk hits.
    if enabled:
        data=await asyncio.to_thread(local_bytes,p)
        if data:return data
    async with lock:
        if enabled and cached(p):
            data=await asyncio.to_thread(local_bytes,p)
            if data:return data
        if not manual and failure(p):return
        urls=known if known is not None else await asyncio.to_thread(sources,pkg)
        if not urls:return
        reason="图片不可用"
        async with slots:
            attempts=0
            for url in urls:
                if blocked.get(urlsplit(url).hostname,0)>time.time():
                    if not attempts:reason="站点冷却"
                    continue
                if attempts>=2:break
                attempts+=1
                try:
                    data=await fetch_image(url)
                    await asyncio.to_thread(store,p,data)
                    return data
                except Exception as e:
                    reason=describe(e)
                    if reason in ("HTTP 403","HTTP 429","返回网页或验证页"):break
            if attempts and reason!="站点冷却":
                await asyncio.to_thread(remember,p,reason)


@router.get("/api/artwork/{pkg}")
async def image(pkg:str,request:Request):
    if (request.headers.get("host") not in ("127.0.0.1:8000","localhost:8000")
            or request.headers.get("sec-fetch-site") not in ("same-origin","none")
            or len(pkg)>200 or not hot.PKG.fullmatch(pkg)):
        raise HTTPException(403)
    data=await load(pkg)
    if not data:raise HTTPException(404)
    return Response(data,media_type=mime(data),headers={"Cache-Control":"private, max-age=3600","X-Content-Type-Options":"nosniff"})

def pending_source(item_id):
    return get_connection().execute(
        """SELECT detail_url,icon_url FROM daily_updates WHERE id=?
           AND source IN ('apkvision_updated','apkvision_new') AND package_name LIKE '@%'""",
        (item_id,)).fetchone()


@router.get("/api/artwork/pending/{item_id}")
async def pending_image(item_id:int,request:Request):
    if (request.headers.get("host") not in ("127.0.0.1:8000","localhost:8000")
            or request.headers.get("sec-fetch-site") not in ("same-origin","none")):
        raise HTTPException(403)
    row=await asyncio.to_thread(pending_source,item_id)
    if not row or not row[0]:
        raise HTTPException(404)
    # Use the full, case-sensitive detail URL, never the title or a fake package.
    key=pending_key(row[0])
    data=await load(key,known=[row[1]] if row[1] and allowed(row[1]) else [])
    if not data:raise HTTPException(404)
    return Response(data,media_type=mime(data),headers={"Cache-Control":"private, no-cache","X-Content-Type-Options":"nosniff"})


def pending_key(detail):
    return "@vision-"+hashlib.sha256(detail.encode()).hexdigest()


def catalog_key(row):
    item_id,source,pkg,detail,url=row
    pkg=(pkg or "").strip()
    if hot.PKG.fullmatch(pkg):return pkg.lower()
    if pkg.startswith("@") and source.startswith("apkvision_") and detail:
        return pending_key(detail)
    return ""


def inspect_catalog():
    rows=get_connection().execute("SELECT id,source,package_name,detail_url,icon_url FROM daily_updates WHERE source!='apkcombo'").fetchall()
    enabled=get_settings().icon_cache_mb
    result=[]
    seen={}
    for row in rows:
        key=catalog_key(row)
        if key not in seen:
            p=path(key)
            error=failure(p)
            if not key:reason="未识别包名或详情地址"
            elif not enabled:reason="缓存已关闭"
            elif cached(p):reason=""
            elif error:
                reason={"ValueError":"旧版错误，原因未细分","TimeoutError":"图片请求超时"}.get(error,error)+" · 冷却中"
            elif p.is_file():reason="缓存损坏"
            elif not row[4]:reason="无原图地址，待查同包名"
            elif allowed(row[4]) and blocked.get(urlsplit(row[4]).hostname,0)>time.time():
                reason="图片站点冷却"
            else:reason="尚未缓存"
            seen[key]=(reason,bool(key and enabled and reason and not error))
        reason,fillable=seen[key]
        result.append(dict(id=row[0],source=row[1],key=key,reason=reason,fillable=fillable))
    return result


def guard(request):
    if (request.headers.get("host") not in ("127.0.0.1:8000","localhost:8000")
        or request.headers.get("x-hot")!="1"
        or request.headers.get("origin") not in (None,"http://127.0.0.1:8000","http://localhost:8000")):
        raise HTTPException(403)


@router.get("/api/icon-cache/status")
def icon_status(request:Request):
    guard(request)
    return inspect_catalog()


fill_lock=asyncio.Lock()


def get_item(item_id):
    return get_connection().execute("SELECT id,source,package_name,detail_url,icon_url FROM daily_updates WHERE id=?",(item_id,)).fetchone()


@router.post("/api/icon-cache/fill/{item_id}")
async def fill_item(item_id:int,request:Request):
    guard(request)
    if fill_lock.locked() or not get_settings().icon_cache_mb:
        raise HTTPException(409,"补全任务执行中或缓存已关闭")
    async with fill_lock:
        row=await asyncio.to_thread(get_item,item_id)
        key=catalog_key(row) if row else ""
        if not key:return {"ok":False}
        known=None
        if key.startswith("@"):
            known=[row[4]] if row[4] and allowed(row[4]) else []
        p=path(key)
        if not failure(p) and not await asyncio.to_thread(cached,p):
            await load(key,known=known)
        return {"ok":await asyncio.to_thread(cached,p)}

def save_list_images(rows):
    import base64
    for row in rows:
        payload=row.pop("_thumb",None)
        pkg=row.get("package_name","")
        if not payload or len(payload)>32768 or not hot.PKG.fullmatch(pkg):continue
        p=path(pkg)
        if not get_settings().icon_cache_mb or cached(p):continue
        try:
            raw=base64.b64decode(payload,validate=True)
            if raw[:4]!=b"RIFF" or raw[8:12]!=b"WEBP":continue
            with Image.open(io.BytesIO(raw),formats=["WEBP"]) as im:
                if im.width!=im.height or not 40<=im.width<=96:continue
            store(p,decode(raw))
        except (OSError,ValueError,Image.DecompressionBombError):
            continue


@router.post("/api/icon-cache/batch")
def batch_images(request:Request,keys:list[str]):
    guard(request)
    if len(keys)>48:raise HTTPException(400)
    db=current()
    if not db or not get_settings().icon_cache_mb:return {}
    mapped={}
    for key in keys:
        if len(key)>200:continue
        if hot.PKG.fullmatch(key):mapped[key]=path(key).stem
        elif re.fullmatch(r"pending/[0-9]{1,15}",key):
            row=pending_source(int(key.split('/')[1]))
            if row and row[0]:mapped[key]=path(pending_key(row[0])).stem
    blobs=db.batch(mapped.values())
    return {key:"data:"+mime(blobs[k])+";base64,"+base64.b64encode(blobs[k]).decode()
            for key,k in mapped.items() if k in blobs}


@router.get("/api/icon-cache/metrics")
def metrics(request:Request):
    guard(request)
    db=current()
    if not db:return {"ready":False}
    with db.lock:
        return dict(ready=True,keys=len(db.keys),blobs=db.db.execute("SELECT count(*) FROM images").fetchone()[0],
                    size=db.size,memory=db.bytes,legacy=db.db.execute("SELECT count(*) FROM legacy").fetchone()[0])
