"""Bounded, resumable traversal of public APKVision game lists."""
import asyncio
import json
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin, urlsplit, parse_qs

from bs4 import BeautifulSoup

from backend.core import bridge
from backend.core.catalog import vision_home, vision_key
from backend.cron.fixed import ZONE
from backend.db.database import get_connection

_gate = asyncio.Lock()
_last = 0.0
_blocked_until = 0.0


def pagination(html, root, url, number):
    """Only follow an advertised consecutive page in this section."""
    soup = BeautifulSoup(html, "html.parser")
    base = urlsplit(root).path.rstrip("/")
    candidates = []
    suspicious = False
    previous = False
    for a in soup.select("a[href],link[rel~=next][href]"):
        label = a.get_text(strip=True).lower()
        marked = ("next" in a.get("rel", []) or "next" in a.get("class", [])
                  or label in ("next","next page","›","»","下一页"))
        if not (marked or label.isdecimal() or "page-numbers" in a.get("class",[])):
            continue
        target = urlsplit(urljoin(url,a["href"]))
        path = target.path.rstrip("/")
        if target.scheme != "https" or target.netloc != "apkvision.org":
            suspicious |= marked
            continue
        m = re.fullmatch(re.escape(base)+r"/(?:page/)?([0-9]{1,7})",path)
        if m and not target.query:
            n = int(m[1])
        elif path == base:
            query = parse_qs(target.query)
            if not target.query:
                n = 1
            elif len(query)==1 and set(query) <= {"page","paged","p"} and re.fullmatch(r"\d{1,7}",next(iter(query.values()))[0]):
                n = int(next(iter(query.values()))[0])
            else:
                suspicious |= marked
                continue
        else:
            suspicious |= marked
            continue
        if n == number+1:
            candidates.append(target._replace(fragment="").geturl())
        elif n > number:
            suspicious = True
        elif n < number:
            previous = True
    if candidates:
        return candidates[0], ""
    if suspicious or soup.select_one(".load-more,[data-next-page],button.next"):
        return None, "下一页链接不可用"
    return None, "" if previous else "无法确认分页终点"


def state(source, data=None):
    db = get_connection()
    try:
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS vision_scan(source TEXT PRIMARY KEY, payload TEXT NOT NULL)")
            if data is not None:
                db.execute("INSERT OR REPLACE INTO vision_scan VALUES(?,?)",(source,json.dumps(data)))
                return
            row = db.execute("SELECT payload FROM vision_scan WHERE source=?",(source,)).fetchone()
            return json.loads(row[0]) if row else {}
    finally:
        db.close()


class Pause(Exception):
    pass


async def request(operation, deadline, detail=False):
    from backend.cron import update_tracker as t
    global _last, _blocked_until
    async with _gate:
        cfg = t.get_settings()
        if time.monotonic() < _blocked_until:
            raise Pause("站点冷却中")
        gap = max(12, cfg.page_gap, cfg.detail_gap if detail else 0)
        delay = max(0, _last + gap - time.monotonic())
        if time.monotonic()+delay >= deadline:
            raise Pause("本轮时间预算已到，下次计划续查")
        if delay:
            await asyncio.sleep(delay)
        if bridge.automatic.get() and not t.get_settings().auto_collect:
            raise Pause("自动采集已暂停")
        try:
            return await operation()
        except PermissionError:
            _blocked_until = time.monotonic()+max(30,cfg.cooldown_minutes)*60
            raise
        finally:
            _last = time.monotonic()


def cached_rows(source):
    db = get_connection()
    try:
        by_url, packages = {}, {}
        for r in db.execute("""SELECT source,detail_url,package_name,version_name,updated_at,vision_no_pkg
                FROM daily_updates WHERE source IN ('apkvision_updated','apkvision_new')"""):
            key = vision_key(r[1])
            if not key:
                continue
            if r[2] and not r[2].startswith("@"):
                packages.setdefault(key,set()).add(r[2])
            if r[0]==source:
                by_url[key] = tuple(r[2:])
        return by_url,packages
    finally:
        db.close()


def fingerprint(row):
    return [vision_key(row["detail_url"]),row.get("version_name") or "",row.get("updated_at") or ""]


async def scan(source, stats, full=False):
    from backend.cron import update_tracker as t
    root = next(t.endpoints(source))[1]
    today = datetime.now(ZONE).date()
    cutoff = (today-timedelta(days=2)).isoformat()
    saved = await asyncio.to_thread(state,source)
    baseline = saved.get("complete","") >= cutoff and not full
    mode = "增量" if baseline else "三天补采"
    # A short incremental pass must not discard the unvisited tail of the
    # previous scan. Expire entries by observation day, not by release date.
    history = {k:v for k,v in saved.get("history",{}).items() if v[0]>=cutoff} if baseline else {}
    old = {tuple(v[1]) for v in history.values()}
    cached, packages = await asyncio.to_thread(cached_rows,source)
    existing = await asyncio.to_thread(t._load_existing_packages,source)
    deadline = time.monotonic()+600
    url, number = root, 1
    seen, emitted, pages = set(), set(), set()
    markers = []
    memo = saved.get("details",{}) if not full and saved.get("started","")>=cutoff else {}
    saved.update(details=memo,started=today.isoformat())
    unknown = 0
    undated_pages = 0
    stats.update(method=mode,raw=0,count=0,new=0,pending=0,warning="")
    try:
        while url:
            stats["method"] = f"{mode} · 第 {number} 页"
            raw = await request(lambda:t._fetch_page(url),deadline)
            try:
                page = t.parse_rows(raw,"vision")
            except ValueError:
                if number != 1:
                    raise
                home = await request(lambda:t._fetch_page("https://apkvision.org/"),deadline)
                page = t.parse_rows(vision_home(home,source),"vision")
                raw = ""
            signature = [fingerprint(r) for r in page]
            keys = tuple(s[0] for s in signature)
            if keys in pages or all(k in seen for k in keys):
                raise Pause("重复页，停止翻页，未确认三天覆盖")
            pages.add(keys)
            stats["raw"] += len(page)
            if number==1:
                head = signature
            markers.extend(signature)
            next_url, problem = pagination(raw,root,url,number)
            overlap = bool(old) and all((f[1] or f[2]) and tuple(f) in old for f in signature)
            dates = []
            batch = []
            try:
                for r in page:
                    key = vision_key(r["detail_url"])
                    if key in seen:
                        dates.append(r.get("updated_at"))
                        continue
                    seen.add(key)
                    prev = cached.get(key)
                    same = prev and r["version_name"] and prev[1]==r["version_name"]
                    matches = packages.get(key,set())
                    if not r["package_name"] and len(matches)==1:
                        r["package_name"] = next(iter(matches))
                    if same and not r["updated_at"]:
                        r["updated_at"] = prev[2]
                    detail = memo.get(key)
                    if detail and detail[0]==fingerprint(r):
                        r.update(detail[1])
                    elif not r["updated_at"] or (not bridge.automatic.get() and not r["package_name"]
                                              and not (same and prev[3])):
                        before = fingerprint(r)
                        r["_vision_new"] = source=="apkvision_new"
                        await request(lambda:t.enrich(r,"vision"),deadline,True)
                        if r.get("updated_at"):
                            memo[key] = [before,{k:r[k] for k in ("updated_at","package_name","version_name","vision_no_pkg") if k in r}]
                    day = r["updated_at"]
                    dates.append(day)
                    if day and day < cutoff:
                        continue
                    if not day:
                        unknown += 1
                    pkg = r["package_name"] or "@"+r["detail_url"]
                    if pkg in emitted:
                        continue
                    r["package_name"] = pkg
                    emitted.add(pkg)
                    batch.append(r)
            finally:
                if batch:
                    await t.save_incremental(source,batch)
                    stats["count"] += len(batch)
                    stats["new"] += sum(r["package_name"] not in existing for r in batch)
                    stats["pending"] += sum(r["package_name"].startswith("@") for r in batch)
                    t.set_last_modified(datetime.now(timezone.utc))
                if memo:
                    await asyncio.to_thread(state,source,saved)
            past = bool(dates) and all(d and d < cutoff for d in dates)
            undated_pages = 0 if any(dates) else undated_pages+1
            if past or overlap or not next_url:
                if not (past or overlap) and problem:
                    raise Pause(problem)
                if unknown:
                    saved.pop("cursor",None)
                    await asyncio.to_thread(state,source,saved)
                    raise Pause(f"{unknown} 款日期待确认，三天覆盖未核实")
                for f in markers:
                    history[f[0]] = [today.isoformat(),f]
                await asyncio.to_thread(state,source,dict(complete=today.isoformat(),history=history))
                stats["method"] += " · "+("已越过日期边界" if past else "已衔接上轮" if overlap else "已到末页")
                return
            if undated_pages>=2:
                raise Pause("连续页面及详情均无日期，无法判断三天边界")
            # Commit cursor only after all rows on this page are durable.
            cursor = saved.get("cursor",{})
            if number==1 and cursor.get("head")==head and cursor.get("day","")>=cutoff and not full:
                resume = cursor["url"]
                # Validate persisted URLs with the same allowlist as live links.
                from html import escape
                check,_ = pagination('<a rel="next" href="'+escape(resume)+'">Next</a>',root,root,cursor["number"]-1)
                if check==resume:
                    next_url,number = resume,cursor["number"]-1
                    markers.extend(cursor.get("tail",[]))
            number += 1
            url = next_url
            # Never skip an unresolved date on a future pass.
            if unknown:
                saved.pop("cursor",None)
            else:
                saved["cursor"] = dict(head=head,day=today.isoformat(),url=url,
                                       number=number,tail=markers[len(head):])
            await asyncio.to_thread(state,source,saved)
    except Pause as exc:
        stats["warning"] = str(exc)
