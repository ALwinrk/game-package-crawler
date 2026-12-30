"""Read dated worksheets through the public view, or a local WPS synced copy."""

import asyncio
import csv
import io
import hashlib
import json
import re
import time
from datetime import date, timedelta
from pathlib import Path

from backend import hot

config = Path("data/hot-url.txt")
book = Path("data/hot.xlsx")
status = dict(message="请设置只读链接", busy=False, total=0, completed=0, failed=[])
wake = asyncio.Event()
URL = re.compile(r"https://www\.kdocs\.cn/l/[a-zA-Z0-9_-]{5,100}")
TAB = ".et-status-sheet-item .sheet-name"
BOX = ".name-box input.edit-box"


def schedule(names, full, today=None):
    today = today or date.today()
    since = (today - timedelta(days=29)).isoformat()
    days = [
        (title, day)
        for title, day in hot.dates(names, today)
        if since <= day <= today.isoformat()
    ]
    if not days:
        raise ValueError("没有日期分表")
    with hot.db() as c:
        seen = dict(c.execute("SELECT title,checked FROM sheets"))
    cutoff = (date.today() - timedelta(days=7)).isoformat()
    return [
        (t, d)
        for i, (t, d) in enumerate(days)
        if full
        or t not in seen
        or i == 0
        or (d >= cutoff and time.time() - seen[t] >= 86400)
    ]


def save_batch(batch):
    with hot.db() as c:
        keys = set()
        for title, day, rows in batch:
            keys.update(hot.ingest(c, title, day, rows))
        hot.rebuild(c, keys)


def save(title, day, rows):
    save_batch([(title, day, rows)])


def seed(file):
    """Optional private starter list. Never replace an existing monitoring database."""
    if not file.is_file() or file.stat().st_size > 2_000_000:
        return
    with hot.db() as c:
        if c.execute("SELECT 1 FROM entries LIMIT 1").fetchone():
            return
        keys = set()
        for entry in json.loads(file.read_text(encoding="utf-8-sig")):
            day = date.fromisoformat(entry["day"])
            title = entry["title"]
            if list(hot.dates([title], day)) != [(title, day.isoformat())]:
                raise ValueError("初始名单日期错误")
            keys.update(hot.ingest(c, title, day.isoformat(), entry["rows"]))
            # A partial list must not mark a remote sheet as synchronized.
            c.execute("DELETE FROM sheets WHERE title=?", (title,))
        hot.rebuild(c, keys)


def filename_key(name):
    return hashlib.sha256(hot.norm(name).casefold().encode()).hexdigest()


def workbook_days(names,today):
    # WPS usually orders tabs newest first. Accept ascending workbooks too.
    dates=[]
    for name in names:
        text=hot.norm(name)
        m=re.fullmatch(r"(\d{4})[-.](\d{1,2})[-.](\d{1,2})(?:\s*\(\d+\))?",text)
        if m:
            try:dates.append((name,date(*map(int,m.groups())).isoformat()))
            except ValueError:pass
    cn=list(hot.dates(names,today))
    if len(cn)>1:
        seq=[int(x[1][5:7])*32+int(x[1][-2:]) for x in cn]
        direction=sum((1 if b>a else -1) for a,b in zip(seq,seq[1:]) if 0<abs(b-a)<192)
        if direction>0:cn=list(hot.dates(reversed(names),today))
    return sorted([r for r in dates+cn if r[1]<=today.isoformat()],key=lambda r:r[1],reverse=True)


def local(full,source=None,filename=None,scope="recent"):
    from openpyxl import load_workbook
    from backend.cron.fixed import ZONE
    from datetime import datetime
    today=datetime.now(ZONE).date()
    name=filename or book.name
    key=filename_key(name)
    prefix="" if key==filename_key("hot.xlsx") else "xlsx-"+key+":"
    wb=load_workbook(source if source is not None else book,read_only=True,data_only=True,keep_links=False)
    try:
        days=workbook_days(wb.sheetnames,today)
        if not days:raise ValueError("未找到有效日期分表")
        with hot.db() as c:
            c.execute("CREATE TABLE IF NOT EXISTS hot_books(key TEXT PRIMARY KEY,latest TEXT NOT NULL,history INTEGER NOT NULL)")
            base=c.execute("SELECT latest,history FROM hot_books WHERE key=?",(key,)).fetchone()
            if base:
                if days[0][1]<base[0]:raise ValueError("文件早于已记录的最新日期，未覆盖数据")
            if base and (base[1] or scope!="all"):
                todo=[r for r in days if r[1]==days[0][1]]
                label="最新一天"
            elif scope=="all":
                todo=days
                label="全部日期"
            else:
                todo=[r for r in days if r[1]>=(today-timedelta(days=29)).isoformat()]
                label="近 30 天"
            if not todo:raise ValueError("近 30 天没有日期分表，请选择全部日期")
            status.update(total=len(todo),scope=label,latest=todo[0][1])
            keys=set()
            for title,day in todo:
                try:
                    sheet=wb[title]
                    sheet.reset_dimensions()
                    keys.update(hot.ingest(c,prefix+title,day,sheet.iter_rows(values_only=True)))
                except ValueError:
                    status["failed"].append(title)
                status["completed"]+=1
            hot.rebuild(c,keys)
            if not status["failed"]:
                c.execute("INSERT OR REPLACE INTO hot_books VALUES(?,?,?)",(key,todo[0][1],int(scope=="all" or bool(base and base[1]))))
    finally:
        wb.close()


def import_book(stream,filename,scope):
    from zipfile import ZipFile
    with ZipFile(stream) as archive:
        if sum(i.file_size for i in archive.infolist())>1024**3:
            raise ValueError("解压后工作簿过大")
    stream.seek(0)
    before=begin_sync()
    local(True,stream,filename,scope)
    failed=status["failed"]
    status.update(message=("部分分表失败" if status["completed"]>len(failed) else "读取失败")
                  if failed else "同步完成")
    report=finish_sync(before,True)
    notify(report)
    return report


async def read_range(page, address):
    box = page.locator(BOX)
    await box.click()
    await box.press("Control+a")
    await box.press_sequentially(address)
    if (await box.input_value()).upper() != address:
        raise ValueError("选区失败")
    await box.press("Enter")
    await page.wait_for_timeout(300)
    # Only observe text supplied by this page's copy event. Never read the OS clipboard.
    await page.evaluate("""() => {
      window.__hotText = '';
      if(window.__hotBound) return;
      window.__hotBound=true;
      const read=e=>{
        const data=e.clipboardData;
        if(!data)return;
        const value=data.getData('text/plain');
        if(value){window.__hotText=value;return}
        const html=data.getData('text/html');
        if(!html)return;
        const doc=document.createElement('template');
        doc.innerHTML=html;
        window.__hotText=Array.from(doc.content.querySelectorAll('tr'),r=>
          Array.from(r.cells,c=>c.textContent.replace(/[\\r\\n\\t]/g,' ')).join('\\t')).join('\\n');
      };
      document.addEventListener('copy',read);
      window.addEventListener('copy',read);
    }""")
    await page.keyboard.press("Control+c")
    await page.wait_for_function("window.__hotText.length>0", timeout=4500)
    text = await page.evaluate("window.__hotText")
    await page.keyboard.press("Escape")
    return list(csv.reader(io.StringIO(text), delimiter="\t"))


async def read_tab(page, title):
    close = page.locator(
        ".wps-login-panel__header button:has(.kd-icon-symbol_cross_two)"
    ).first
    if await close.is_visible():
        await close.click()
    tab = page.locator(TAB).filter(has_text=re.compile("^" + re.escape(title) + "$"))
    await tab.evaluate("e=>e.scrollIntoView({block:'nearest',inline:'center'})")
    await tab.click(timeout=2500)
    await page.wait_for_function(
        """name=>[...document.querySelectorAll(
        '.et-status-sheet-item.selected .sheet-name')].some(e=>e.textContent===name)""",
        arg=title,
    )
    await page.wait_for_timeout(900)
    # Locate section boundaries first. Do not request data columns of other sections.
    names = await read_range(page, "A1:A256")
    start = next(
        (i for i, r in enumerate(names) if r and hot.norm(r[0]) == "国外游戏"), None
    )
    if start is None:
        raise ValueError("未找到国外游戏")
    end = start
    for j, r in enumerate(names[start + 1 :], start + 1):
        v = hot.norm(r[0]) if r else ""
        if hot.boundary(v) or (len(r) > 1 and hot.norm(r[1]) == "发布平台"):
            break
        if v:
            end = j
    if end == 255:
        raise ValueError("分区超出安全范围，请使用同步副本")
    rows = await read_range(page, f"A{start+1}:I{end+1}")
    if (
        not rows
        or not rows[0]
        or hot.norm(rows[0][0]) != "国外游戏"
        or len(rows) < end - start + 1
    ):
        raise ValueError("读取不完整")
    return rows


async def online(url, full):
    from backend.core.browser_manager import get_browser_manager

    manager = get_browser_manager()
    if not await manager.start():
        raise RuntimeError("Chromium")
    from backend.core.network import browser_proxy

    # Dedicated context so long backfills do not occupy a scraper slot.
    page = await manager._browser.new_page(
        proxy=browser_proxy(url), accept_downloads=False
    )
    try:
        page.set_default_timeout(8000)
        await page.goto(url, wait_until="domcontentloaded", timeout=60000)
        await page.locator(TAB).first.wait_for(state="attached", timeout=60000)
        await page.wait_for_timeout(2500)
        await page.keyboard.press("Escape")
        names = await page.locator(TAB).all_text_contents()
        todo = await asyncio.to_thread(schedule, names, full)
        status.update(total=len(todo))
        batch = []
        failures = 0
        for title, day in todo:
            try:
                rows = await read_tab(page, title)
                skipped=set()
                if not hot.parse(rows,skipped) and not skipped:
                    raise ValueError("空表")
                batch.append((title, day, rows))
                failures = 0
            except Exception as exc:
                status["failed"].append(title)
                if not isinstance(exc, (ValueError, StopIteration)):
                    failures += 1
            status["completed"] += 1
            if len(batch) >= 10:
                await asyncio.to_thread(save_batch, batch)
                batch = []
            if failures >= 3:
                break
            await asyncio.sleep(1)
        if batch:
            await asyncio.to_thread(save_batch, batch)
    finally:
        await page.close()


def snapshot(c):
    return [(r[0],(r[1] or "").strip().lower(),r[2]) for r in c.execute(
        "SELECT k,pkg,name FROM games ORDER BY n DESC,id")]


def begin_sync():
    with hot.db() as c:
        return snapshot(c)


def additions(before,after):
    keys={k for k,_,_ in before}
    packages={pkg for _,pkg,_ in before if pkg}
    unbound={hot.name_key(name) for _,pkg,name in before if not pkg}
    # A pre-existing game gaining a package during sync is still not new.
    packages.update(pkg for k,pkg,_ in after if k in keys and pkg)
    names=[]
    for k,pkg,name in after:
        if k in keys or (pkg and hot.name_key(name) in unbound) or (pkg and pkg in packages) or hot.excluded(name):
            continue
        names.append(name)
        if pkg:packages.add(pkg)
    return names


def latest(c):
    row=c.execute("SELECT id,payload FROM hot_reports ORDER BY id DESC LIMIT 1").fetchone()
    return dict(id=row[0],**json.loads(row[1])) if row else None


def finish_sync(before,full):
    from datetime import datetime
    from backend.cron.fixed import ZONE
    with hot.db() as c:
        names=additions(before,snapshot(c))
        report=dict(stamp=datetime.now(ZONE).strftime("%Y-%m-%d %H:%M:%S"),
                    mode="手动" if full else "自动",names=names,
                    message=status["message"],total=status["total"],scope=status.get("scope",""),latest=status.get("latest",""),
                    success=max(0,status["completed"]-len(status["failed"])),
                    failed=list(status["failed"]))
        c.execute("INSERT INTO hot_reports(payload) VALUES(?)",(json.dumps(report,ensure_ascii=False),))
        c.execute("DELETE FROM hot_reports WHERE id <= (SELECT max(id)-30 FROM hot_reports)")
        return latest(c)


def notify(report):
    import sys
    if sys.platform!="win32":return
    import ctypes,threading
    names=report["names"]
    text=f"{report['message']} · 成功读取 {report['success']}/{report['total']} 张分表"
    if names or report["success"]:
        text+=f"\n本轮新增 {len(names)} 款\n"+"\n".join(names[:10])
    if len(names)>10:text+="\n完整名单请查看热游更新 → 同步结果"
    threading.Thread(target=ctypes.windll.user32.MessageBoxW,
                     args=(None,text,"热游"+report["mode"]+"同步结果",0x10040),daemon=True).start()


async def sync_loop():
    try:
        await asyncio.to_thread(seed, Path("data/hot-seed.json"))
    except (ValueError, KeyError, TypeError, OSError):
        from loguru import logger

        logger.warning("初始名单无法读取，继续正常同步")
    from backend.config import get_settings
    from backend.cron.fixed import ZONE,TIMES,claim
    from datetime import datetime
    while True:
        now=datetime.now(ZONE)
        scheduled=now.strftime('%H:%M')==TIMES[0] and await asyncio.to_thread(claim,'sheet',now)
        if not wake.is_set() and not (scheduled and get_settings().hot_auto):
            try:await asyncio.wait_for(wake.wait(),15)
            except asyncio.TimeoutError:pass
            continue
        while status["busy"]:
            await asyncio.sleep(1)
        full = wake.is_set()
        wake.clear()
        status.update(busy=True, scope="",latest="",total=0, completed=0, failed=[], message="正在读取")
        before=None
        try:
            before=await asyncio.to_thread(begin_sync)
            url = (
                config.read_text(encoding="utf-8-sig").strip()
                if config.exists()
                else ""
            )
            if URL.fullmatch(url):
                await online(url, full)
            elif book.exists():
                await asyncio.to_thread(local, full)
            else:
                status.update(message="请设置金山链接或放入 data/hot.xlsx")
            if URL.fullmatch(url) or book.exists():
                status.update(
                    message=(
                        ("同步失败，所有分表均未读取" if len(status["failed"])>=status["completed"] else "部分同步成功，请检查失败的分表")
                        if status["failed"]
                        else "同步完成"
                    )
                )
        except Exception as exc:
            status.update(
                message="读取失败，请检查链接、网络及工作表权限 · " + type(exc).__name__
            )
        finally:
            try:
                if before is not None:
                    report=await asyncio.to_thread(finish_sync,before,full)
                    notify(report)
            except Exception:
                from loguru import logger
                logger.exception("同步结果通知失败")
            finally:
                status.update(busy=False)
