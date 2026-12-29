"""One durable hot-list job. A checkpoint and its observations commit together."""
from datetime import datetime
import time
from backend import hot
from backend.cron.fixed import ZONE

ACTIVE="paused=0 AND low<3 AND trim(pkg)!='' AND (res=0 OR launched='')"
OPEN=("running","paused","waiting","interrupted","blocked")
SCHEMA="""
CREATE TABLE IF NOT EXISTS hot_job(
 id INTEGER PRIMARY KEY,mode TEXT,state TEXT,day TEXT,note TEXT);
CREATE TABLE IF NOT EXISTS hot_tasks(
 pos INTEGER PRIMARY KEY,pkg TEXT UNIQUE,done TEXT DEFAULT '');
CREATE INDEX IF NOT EXISTS hot_remaining ON hot_tasks(done,pos);
CREATE TABLE IF NOT EXISTS hot_requests(
 id INTEGER PRIMARY KEY,last INTEGER DEFAULT 0,day TEXT DEFAULT '',n INTEGER DEFAULT 0);
INSERT OR IGNORE INTO hot_requests(id) VALUES(1);
"""


def today():
    return datetime.now(ZONE).date().isoformat()


def init():
    with hot.db() as c:
        c.executescript(SCHEMA)
        c.execute("UPDATE hot_job SET state='interrupted',note='上次任务中断，点击继续' WHERE state='running'")


def status():
    with hot.db() as c:
        job=c.execute("SELECT * FROM hot_job").fetchone()
        if not job:return {}
        counts=dict(c.execute("SELECT done,count(*) FROM hot_tasks GROUP BY done"))
        return dict(job,total=sum(counts.values()),remaining=counts.get("",0),
                    cached=counts.get("local",0),skipped=counts.get("skip",0),
                    unknown=counts.get("unknown",0))


def state(value,note):
    with hot.db() as c:
        c.execute("UPDATE hot_job SET state=?,note=?",(value,note))


def prepare(mode,ids=None):
    day=today()
    with hot.db() as c:
        c.execute("BEGIN IMMEDIATE")
        job=c.execute("SELECT * FROM hot_job").fetchone()
        if mode=="resume":
            if not job or job["state"] not in OPEN:return "没有可继续的任务"
            c.execute("UPDATE hot_job SET state='running',note=''")
            return ""
        auto=mode=="auto"
        if job and job["state"] in OPEN:
            if not auto and job["state"]=="waiting":pass
            elif not auto or job["mode"]!="auto" or job["state"] in ("paused","interrupted","running"):
                return "已有未完成任务，请先继续或停止"
            if auto and job["state"]=="blocked":
                c.execute("UPDATE hot_job SET state='running',note=''")
                return ""
        params=[]
        where=ACTIVE
        if mode=="single" and (not ids or len(ids)!=1):
            return "请选择一款游戏"
        if mode in ("page","single"):
            if not ids or len(ids)>50:return "当前页没有可查游戏"
            where+=" AND id IN ("+",".join("?" for _ in ids)+")"
            params=list(ids)
        midnight=int(datetime.now(ZONE).replace(hour=0,minute=0,second=0,microsecond=0).timestamp())
        # Older carry-over takes precedence over repeated checks on subsequent days.
        sql=f"""SELECT lower(trim(pkg)) AS p,max(res) AS reserve,max(checked) AS last,
                  min(due) AS due,min(id) AS first_id FROM games WHERE {where} GROUP BY p
                  ORDER BY (min(due)<0) DESC,(max(checked)<?) DESC,reserve DESC,last,due,first_id"""
        rows=c.execute(sql,(*params,midnight-86400)).fetchall()
        tasks=[(r["p"],) for r in rows if hot.PKG.fullmatch(r["p"])]
        if mode=="single" and not tasks:return "游戏缺少有效包名或监控已暂停"
        c.execute("DELETE FROM hot_tasks")
        c.executemany("INSERT INTO hot_tasks(pkg) VALUES(?)",tasks)
        c.execute("INSERT OR REPLACE INTO hot_job VALUES(1,?,?,?,'')",(mode,"running",day))
    return ""


def next_item():
    with hot.db() as c:
        row=c.execute("SELECT pkg FROM hot_tasks WHERE done='' ORDER BY pos LIMIT 1").fetchone()
        if not row:return "",[]
        rows=c.execute(f"SELECT * FROM games WHERE lower(trim(pkg))=? AND {ACTIVE} ORDER BY res DESC,id",(row[0],)).fetchall()
        return row[0],[dict(x) for x in rows]


def mark(c,pkg,result):
    c.execute("UPDATE hot_tasks SET done=? WHERE pkg=?",(result,pkg))


def skip(pkg):
    with hot.db() as c:mark(c,pkg,"skip")


def permission(auto,gap):
    """Reserve before sending, including attempts interrupted by reboot."""
    now=int(time.time())
    day=today()
    with hot.db() as c:
        c.execute("BEGIN IMMEDIATE")
        r=c.execute("SELECT * FROM hot_requests").fetchone()
        n=r["n"] if r["day"]==day else 0
        wait=r["last"]+gap-now
        if wait>0:return wait
        c.execute("UPDATE hot_requests SET last=?,day=?,n=?",(now,day,n+int(auto)))
        return 0
