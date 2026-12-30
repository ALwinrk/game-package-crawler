"""Local package artwork. Image requests never initiate store lookups."""
import asyncio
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
    return sorted(dict.fromkeys(clean),key=lambda u:"apkcombo.com" in u)


def failure(p):
    marker=p.with_suffix(".err")
    try:
        if marker.stat().st_mtime>time.time()-21600:
            return marker.read_text(encoding="utf8")
    except OSError:
        pass
    return ""


def remember(p,reason):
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
            if r.status!=200:
                raise ValueError(f"HTTP {r.status}")
            data=bytearray()
            async for part in r.content.iter_chunked(65536):
                data.extend(part)
                if len(data)>2097152:raise ValueError("图片过大")
    return await asyncio.to_thread(decode,data)


async def load(pkg,manual=False,known=None):
    pkg=pkg.strip().lower()
    p=path(pkg)
    async with locks[int(p.stem[:2],16)%64]:
        if p.is_file() and get_settings().icon_cache_mb:
            try:
                return await asyncio.to_thread(p.read_bytes)
            except OSError:
                pass
        if not manual and failure(p):return
        urls=known if known is not None else await asyncio.to_thread(sources,pkg)
        if not urls:return
        reason="图片不可用"
        async with slots:
            for url in urls[:2]:
                try:
                    data=await fetch_image(url)
                    await asyncio.to_thread(store,p,data)
                    return data
                except Exception as e:
                    reason=str(e) if isinstance(e,ValueError) and str(e).startswith("HTTP ") else type(e).__name__
            await asyncio.to_thread(remember,p,reason)


@router.get("/api/artwork/{pkg}")
async def image(pkg:str,request:Request):
    if (request.headers.get("host") not in ("127.0.0.1:8000","localhost:8000")
            or request.headers.get("sec-fetch-site") not in ("same-origin","none")
            or len(pkg)>200 or not hot.PKG.fullmatch(pkg)):
        raise HTTPException(403)
    data=await load(pkg)
    if not data:raise HTTPException(404)
    return Response(data,media_type="image/png",headers={"Cache-Control":"private, max-age=3600","X-Content-Type-Options":"nosniff"})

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
    if not row or not row[0] or not row[1] or not allowed(row[1]):
        raise HTTPException(404)
    # Use the full, case-sensitive detail URL, never the title or a fake package.
    key="@vision-"+hashlib.sha256(row[0].encode()).hexdigest()
    data=await load(key,known=[row[1]])
    if not data:raise HTTPException(404)
    return Response(data,media_type="image/png",headers={"Cache-Control":"private, no-cache","X-Content-Type-Options":"nosniff"})
