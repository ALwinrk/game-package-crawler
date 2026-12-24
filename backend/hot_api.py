"""Loopback-only dashboard and low-priority monitor."""

import asyncio
import re
import time
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException, Request
from bs4 import BeautifulSoup

from backend import hot, hot_sync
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
        total = c.execute("SELECT count(*) FROM games WHERE " + where, args).fetchone()[
            0
        ]
        rows = c.execute(
            "SELECT * FROM games WHERE "
            + where
            + " ORDER BY pending DESC,n DESC,id LIMIT 50 OFFSET ?",
            (*args, 50 * (max(1, min(page, 100000)) - 1)),
        )
        items = []
        for r in rows:
            v = dict(r)
            v["versions"] = [
                dict(x)
                for x in c.execute("SELECT * FROM versions WHERE id=?", (r["id"],))
            ]
            v["events"] = [
                dict(x)
                for x in c.execute(
                    "SELECT * FROM alerts WHERE id=? ORDER BY seq DESC LIMIT 10",
                    (r["id"],),
                )
            ]
            items.append(v)
        return dict(items=items, total=total, **summary(c))


def summary(c):
    return dict(
        pending=c.execute("SELECT count(*) FROM games WHERE pending=1").fetchone()[0],
        seq=c.execute("SELECT ifnull(max(seq),0) FROM alerts").fetchone()[0],
        sheets=c.execute("SELECT count(*) FROM sheets").fetchone()[0],
        sync=hot_sync.status.copy(),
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
            if not hot.acknowledge(c, i, int(body.get("seq", 0))):
                raise HTTPException(409, "有新提醒，请刷新后确认")
        elif op == "track":
            c.execute("UPDATE games SET tracking=1,res=0,due=-1 WHERE id=?", (i,))
        elif op == "pause":
            c.execute("UPDATE games SET paused=1-paused WHERE id=?", (i,))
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


def next_jobs():
    with hot.db() as c:
        r = c.execute(
            """SELECT pkg FROM games WHERE paused=0 AND low<3 AND pkg!=''
            AND (res=0 OR launched='') AND due<=? ORDER BY due LIMIT 1""",
            (time.time(),),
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
                    problem = "无有效版本，将重试"
            c.execute(
                """UPDATE games SET checked=?,due=?,problem=?,icon=coalesce(?,icon) WHERE id=?""",
                (now, now + hot.interval(row), problem, icon[0] if icon else None, i),
            )


async def scan(rows):
    from backend.core.http_client import http_get
    from backend.core.orchestrator import query_single

    pkg = rows[0]["pkg"]
    states, infos, cache = {}, [], {}
    if any(not r["res"] for r in rows):
        result = await asyncio.wait_for(query_single(pkg), 180)
        infos = [
            (s, v.version or v.version_name, v.version_code)
            for s, v in (result.results or {}).items()
            if not v.error and v.package == pkg and v.listing != "历史记录"
        ]
    for r in rows:
        if r["res"]:
            region = next(
                (
                    code
                    for key, code in (
                        ("日服", "jp"),
                        ("韩服", "kr"),
                        ("台服", "tw"),
                        ("港服", "hk"),
                        ("东南亚", "sg"),
                    )
                    if key in r["name"]
                ),
                "us",
            )
            if region not in cache:
                status_code, html = await http_get(
                    f"https://play.google.com/store/apps/details?id={pkg}&hl=en&gl={region}"
                )
                cache[region] = (
                    await asyncio.to_thread(launch_state, html, pkg)
                    if status_code == 200
                    else "未确认"
                )
            states[r["id"]] = (region.upper(), cache[region])
    return infos, states


async def monitor():
    bridge.priority.set(10)
    bridge.automatic.set(True)
    next_match = 0
    sent = None
    while True:
        try:
            if time.monotonic() >= next_match:
                await asyncio.to_thread(match_local)
                next_match = time.monotonic() + 300
            if bridge.session:
                info = await asyncio.to_thread(status)
                key = (bridge.session, info["seq"], info["pending"])
                if sent != key:
                    await bridge.session.send_json(
                        dict(hot=True, seq=info["seq"], pending=info["pending"])
                    )
                    sent = key
            rows = await asyncio.to_thread(next_jobs)
            if rows and not hot_sync.status["busy"]:
                try:
                    values = await scan(rows)
                except Exception:
                    values = [], {}
                await asyncio.to_thread(record, rows, *values)
        except Exception as exc:
            from loguru import logger

            logger.warning("热游检测异常 {}", type(exc).__name__)
        await asyncio.sleep(10)
