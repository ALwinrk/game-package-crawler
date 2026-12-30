"""Local-only dated observations and alert ledger."""

import re
import sqlite3
import time
import unicodedata
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlsplit, parse_qs, unquote

from backend.core.version import compare_versions, is_plausible_version

DB = Path("data/hot.db")
PKG = re.compile(r"[A-Za-z]\w*(?:\.[A-Za-z]\w*)+", re.ASCII)
SCHEMA = """
CREATE TABLE IF NOT EXISTS hot_reports(id INTEGER PRIMARY KEY AUTOINCREMENT, payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS hot_aliases(alias TEXT,pkg TEXT COLLATE NOCASE,PRIMARY KEY(alias,pkg));
CREATE TABLE IF NOT EXISTS sheets(title TEXT PRIMARY KEY,day TEXT,checked INTEGER);
CREATE TABLE IF NOT EXISTS entries(title TEXT,k TEXT,day TEXT,n INTEGER,res INTEGER,pkg TEXT,name TEXT,
 PRIMARY KEY(title,k));
CREATE INDEX IF NOT EXISTS times ON entries(k,day DESC);
CREATE TABLE IF NOT EXISTS games(id INTEGER PRIMARY KEY,k TEXT UNIQUE,name TEXT,day TEXT,n INTEGER,
 res INTEGER,low INTEGER,pkg TEXT DEFAULT '',manual INTEGER DEFAULT 0,paused INTEGER DEFAULT 0,
 launched TEXT DEFAULT '',due INTEGER DEFAULT 0,checked INTEGER DEFAULT 0,
 problem TEXT DEFAULT '',icon TEXT DEFAULT '',pending INTEGER DEFAULT 0,tracking INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS due ON games(due) WHERE paused=0 AND low<3 AND pkg!='';
CREATE INDEX IF NOT EXISTS packages ON games(pkg);
CREATE INDEX IF NOT EXISTS hot_normalized_package ON games(lower(trim(pkg)));
CREATE INDEX IF NOT EXISTS rank ON games(pending DESC,n DESC,id);
CREATE TABLE IF NOT EXISTS versions(id INTEGER,source TEXT,base TEXT,bc TEXT,current TEXT,cc TEXT,
 PRIMARY KEY(id,source));
CREATE TABLE IF NOT EXISTS alerts(seq INTEGER PRIMARY KEY,id INTEGER,kind TEXT,detail TEXT,
 stamp TEXT DEFAULT (datetime('now','localtime')),done INTEGER DEFAULT 0, UNIQUE(id,kind,detail));
CREATE INDEX IF NOT EXISTS history ON alerts(id,seq DESC);
"""


@contextmanager
def db():
    DB.parent.mkdir(exist_ok=True, parents=True)
    c = sqlite3.connect(DB, timeout=20)
    c.row_factory = sqlite3.Row
    try:
        with c:
            yield c
    finally:
        c.close()


def init():
    with db() as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript(SCHEMA)
        # Purge only local hot-list rows. Leave worksheets and shared sources intact.
        c.create_function("excluded_hot",1,excluded,deterministic=True)
        c.execute("DELETE FROM entries WHERE excluded_hot(name)")
        c.execute("DELETE FROM versions WHERE id IN (SELECT id FROM games WHERE excluded_hot(name))")
        c.execute("DELETE FROM alerts WHERE id IN (SELECT id FROM games WHERE excluded_hot(name))")
        c.execute("DELETE FROM games WHERE excluded_hot(name)")
        if "gid" not in {r[1] for r in c.execute("PRAGMA table_info(entries)")}:
            c.execute("ALTER TABLE entries ADD COLUMN alias TEXT")
            c.execute("ALTER TABLE entries ADD COLUMN gid TEXT")
            c.execute("CREATE INDEX hot_alias ON entries(alias)")
            c.execute("CREATE INDEX hot_gid ON entries(gid,day DESC)")
            c.create_function("hot_alias_key",1,name_key)
            c.execute("UPDATE entries SET alias=hot_alias_key(name)")
            for row in c.execute("SELECT * FROM games ORDER BY manual DESC,day DESC,n DESC,id").fetchall():
                if row["pkg"]:
                    c.execute("INSERT OR IGNORE INTO hot_aliases VALUES(?,?)",(name_key(row["name"]),row["pkg"]))
                target=identity(row["pkg"],name_key(row["name"]))
                move_game(c,row,target)
            rebuild(c,{r[0] for r in c.execute("SELECT DISTINCT alias FROM entries")})


def excluded(name):
    text=re.sub(r"[\s\u200b-\u200d\ufeff]+","",norm(name))
    return "玩家移植" in text or "网页版" in text or "網頁版" in text


def norm(v):
    return unicodedata.normalize("NFKC", str(v if v is not None else "")).strip()


def dates(names, today):
    # Newest first. Suffixes are WPS copy counters, not years.
    year, prev = today.year, today.month
    for title in names:
        m = re.match(r"^(?:(\d{4})年)?(\d{1,2})月(\d{1,2})日", norm(title))
        if not m:
            continue
        y, month, day = m.groups()
        month = int(month)
        candidate = int(y) if y else year - int(month > prev + 6)
        try:
            d = date(candidate, month, int(day))
        except ValueError:
            continue
        year, prev = candidate, month
        yield title, d.isoformat()


def package(link):
    try:
        url = urlsplit(link)
        if url.scheme not in ("https", "http"):
            return ""
        if url.hostname == "play.google.com":
            p = parse_qs(url.query).get("id", [""])[0]
        elif url.hostname == "apkcombo.com" and "package=" in url.fragment:
            p = parse_qs(url.fragment).get("package", [""])[0]
        elif url.hostname in (
            "apkpure.net",
            "apkpure.com",
            "apkcombo.com",
            "www.apkpure.com",
        ):
            p = next(
                (s for s in reversed(unquote(url.path).split("/")) if PKG.fullmatch(s)),
                "",
            )
        else:
            return ""
        return p if PKG.fullmatch(p) and len(p) < 200 else ""
    except ValueError:
        return ""


def boundary(v):
    return bool(
        re.fullmatch(
            r"(?:国内|国产|海外|PC|苹果|电脑|其他|主机|单机|网页)(?:新游|游戏).*|软件采集|国内手游.*",
            norm(v),
            re.I,
        )
    )


def name_key(name):
    key=re.sub(r"\s+|\([^()]*(?:开测|上线|预约)[^()]*\)", "", norm(name)).casefold()
    return re.sub(r"(?<=.)(?:[-_]?\(?(?:版本?|v)?\d+(?:\.\d+)+版?\)?)$","",key) or key


def identity(pkg,alias):
    return "@pkg:"+pkg.strip().lower() if pkg and PKG.fullmatch(pkg.strip()) else alias


def move_game(c,row,target):
    if row["k"]==target:return
    keep=c.execute("SELECT id FROM games WHERE k=?",(target,)).fetchone()
    if not keep:
        c.execute("UPDATE games SET k=? WHERE id=?",(target,row["id"]))
        return
    # Retain full prior metadata and colliding version histories for upgrades.
    c.execute("CREATE TABLE IF NOT EXISTS hot_merged AS SELECT * FROM games WHERE 0")
    c.execute("INSERT INTO hot_merged SELECT * FROM games WHERE id=?",(row["id"],))
    c.execute("INSERT OR IGNORE INTO versions SELECT ?,source,base,bc,current,cc FROM versions WHERE id=?",(keep[0],row["id"]))
    c.execute("UPDATE OR IGNORE alerts SET id=? WHERE id=?",(keep[0],row["id"]))
    c.execute("""UPDATE games SET pending=max(pending,?),paused=max(paused,?),tracking=max(tracking,?),
        icon=coalesce(nullif(icon,''),?),launched=max(launched,?),checked=max(checked,?) WHERE id=?""",
        (row["pending"],row["paused"],row["tracking"],row["icon"],row["launched"],row["checked"],keep[0]))
    for table in ("versions","alerts"):
        c.execute(f"CREATE TABLE IF NOT EXISTS hot_merged_{table} AS SELECT * FROM {table} WHERE 0")
        c.execute(f"INSERT INTO hot_merged_{table} SELECT * FROM {table} WHERE id=?",(row["id"],))
        c.execute(f"DELETE FROM {table} WHERE id=?",(row["id"],))
    c.execute("DELETE FROM games WHERE id=?",(row["id"],))


def parse(rows, skipped=None, separate=False):
    result = {}
    cols = None
    for row in rows:
        r = [norm(x) for x in row]
        if not r or not r[0]:
            continue
        name = r[0]
        if re.sub(r"\s", "", name) == "国外游戏":
            cols = [re.sub(r"\s", "", v) for v in r]
            if not any("下载量" in v and ("7" in v or "七" in v) for v in cols):
                raise ValueError("无法识别七天下载量")
            continue
        if cols is None:
            continue
        if boundary(name) or any("下载量" in v for v in r[1:]):
            break

        if excluded(name):
            if skipped is not None:
                skipped.add(name)
            continue

        def field(pattern):
            return next((x for h, x in zip(cols, r) if re.search(pattern, h)), "")

        flag = field("新游|状态|预约")
        if re.search(
            r"电脑[端版]|(?<![a-z])pc(?![a-z0-9])|windows版|steam版",
            (name + " " + flag + " " + field("发布平台")).strip(),
            re.I,
        ) and not re.search("安卓|移植手机", name):
            continue
        labels = " ".join(x for h,x in zip(cols,r) if re.search("新游|状态|预约|預約|上线",h))
        category="|".join(re.sub(r"[\s:：_-]+","",v) for v in [name]+[x for h,x in zip(cols,r) if re.search("类型|类别|分类|备注|预约|預約|新游|状态|上线",h)])
        if re.search(r"新版(?:本)?(?:预约|預約)",category) or field("新版(?:本)?(?:预约|預約)") in ("是","1","√","TRUE"):
            if skipped is not None:skipped.add(name)
            continue
        res = int(bool(re.search(
            r"预约|預約|预注册|預註冊|事前登[录錄]|事前登録|사전등록|pre[- ]?regist|即将上线|预计上线|开测|年上线|月上线|日上线",
            name+" "+labels,re.I
        )) and not re.search("已上架|已上线|已上線|正式上线|预约结束|非预约|无需预约",labels+" "+name))
        value = field("(七|7).*下载量").replace(",", "")
        n = (
            int(value.split(".")[0])
            if re.fullmatch(r"\d{1,12}(\.0+)?", value)
            else None
        )
        key = name_key(name)
        if not key or len(key)>180:continue
        direct=field(r"包名|套件名|(?i:package|applicationid)")
        pkg=direct if len(direct)<=200 and PKG.fullmatch(direct) else package(direct) or package(field("链接|地址"))
        if separate and pkg:key+="\x1f"+pkg.lower()
        if key in result:
            old = result[key]
            if old[2] and pkg and old[2].lower() != pkg.lower():
                pkg = "?"
            else:
                pkg = pkg or old[2]
            n = max((i for i in (n, old[0]) if i is not None), default=None)
            res = max(res, old[1])
        result[key] = (n, res, pkg, name)
    if cols is None:
        raise ValueError("未找到国外游戏")
    return result


def ingest(c, title, day, rows):
    skipped=set()
    items = parse(rows, skipped, True)
    if not items and not skipped:
        raise ValueError("空表，保留旧数据")
    old=c.execute("SELECT alias,gid FROM entries WHERE title=?", (title,)).fetchall()
    keys={r[0] for r in old}
    keys.update((r[1],) for r in old if r[1])
    c.execute("DELETE FROM entries WHERE title=?", (title,))
    c.executemany(
        "INSERT INTO entries(title,k,day,n,res,pkg,name,alias) VALUES(?,?,?,?,?,?,?,?)",
        ((title, k, day, *v,name_key(v[3])) for k, v in items.items()),
    )
    c.execute(
        "INSERT OR REPLACE INTO sheets VALUES(?,?,?)", (title, day, int(time.time()))
    )
    return keys | {name_key(v[3]) for v in items.values()}


def rebuild(c, keys):
    affected={k[0] for k in keys if isinstance(k,tuple)}
    for alias in keys:
        if isinstance(alias,tuple):continue
        group=c.execute("SELECT rowid,gid,pkg FROM entries WHERE alias=?",(alias,)).fetchall()
        c.executemany("INSERT OR IGNORE INTO hot_aliases VALUES(?,?)",
                      ((alias,r["pkg"]) for r in group if r["pkg"] and r["pkg"]!="?"))
        packages={identity(r[0],alias) for r in c.execute("SELECT pkg FROM hot_aliases WHERE alias=?",(alias,))}
        fallback=next(iter(packages)) if len(packages)==1 else alias
        if fallback!=alias:
            old=c.execute("SELECT * FROM games WHERE k=?",(alias,)).fetchone()
            if old and (not old["pkg"] or identity(old["pkg"],alias)==fallback):
                move_game(c,old,fallback)
        for r in group:
            target=identity(r["pkg"],fallback)
            affected.add(target)
            if r["gid"]!=target:
                if r["gid"]:affected.add(r["gid"])
                c.execute("UPDATE entries SET gid=? WHERE rowid=?",(target,r["rowid"]))
    for k in sorted(affected):
        rows = c.execute(
            "SELECT * FROM entries WHERE gid=? ORDER BY day DESC,n DESC,rowid", (k,)
        ).fetchall()
        if not rows or not (rows[0]["res"] or any((x["n"] or 0) > 100 for x in rows)):
            c.execute("UPDATE games SET low=3 WHERE k=?", (k,))
            continue
        latest = rows[0]
        pkg=next((r["pkg"] for r in rows if r["pkg"] and r["pkg"]!="?"),"")
        packages={pkg} if pkg else set()
        daily = {}
        for x in rows:
            if x["n"] is not None:
                daily[x["day"]] = max(daily.get(x["day"], 0), x["n"])
        low = 0
        for n in daily.values():
            if n > 100 or low == 3:
                break
            low += 1
        res = latest["res"]
        current = c.execute("SELECT * FROM games WHERE k=?", (k,)).fetchone()
        if current and current["manual"]:
            pkg = current["pkg"]
        if current and not pkg and not packages:
            pkg = current["pkg"]
        if not pkg and k.startswith("@pkg:"):
            stored=c.execute("SELECT pkg FROM hot_aliases WHERE alias=? AND pkg=?",(latest["alias"],k[5:])).fetchone()
            if stored:pkg=stored[0]
        if current and current["pkg"] and current["pkg"].lower()==pkg.lower():
            pkg=current["pkg"]
        if current and current["pkg"].lower() != pkg.lower():
            reset(c, current["id"])
        c.execute(
            """INSERT INTO games(k,name,day,n,res,low,pkg) VALUES(?,?,?,?,?,?,?)
          ON CONFLICT(k) DO UPDATE SET name=excluded.name,day=excluded.day,n=excluded.n,
          res=CASE WHEN tracking THEN 0 ELSE excluded.res END,low=excluded.low,pkg=excluded.pkg""",
            (
                k,
                latest["name"],
                latest["day"],
                latest["n"],
                res,
                0 if res else low,
                pkg,
            ),
        )


def reset(c, i):
    c.execute("DELETE FROM versions WHERE id=?", (i,))
    c.execute("UPDATE alerts SET done=1 WHERE id=?", (i,))
    c.execute(
        "UPDATE games SET pending=0,launched='',due=0,checked=0,problem='',icon='' WHERE id=?",
        (i,),
    )


def interval(row):
    if row["day"] < (date.today() - timedelta(days=90)).isoformat():
        return 86400
    if row["res"]:
        return 7200
    n = row["n"] or 0
    return 1800 if n >= 1000 else 3600 if n >= 500 else 7200 if n >= 200 else 14400


def alert(c, i, kind, detail):
    c.execute(
        "INSERT OR IGNORE INTO alerts(id,kind,detail) VALUES(?,?,?)", (i, kind, detail)
    )
    if c.execute("SELECT changes()").fetchone()[0]:
        c.execute("UPDATE games SET pending=1 WHERE id=?", (i,))


def observe(c, i, source, v, code):
    v = str(v or "").strip().lstrip("vV")
    code = str(code or "")
    if not re.fullmatch(
        r"\d+(?:\.\d+){0,5}(?:[-+a-zA-Z][\w.-]*)?", v
    ) or not is_plausible_version(v):
        return False
    if re.fullmatch(r"20\d{2}-\d{1,2}-\d{1,2}", v):
        return False
    if not re.fullmatch(r"\d{1,18}", code):
        code = ""
    old = c.execute(
        "SELECT * FROM versions WHERE id=? AND source=?", (i, source)
    ).fetchone()
    if not old:
        c.execute(
            "INSERT INTO versions VALUES(?,?,?,?,?,?)", (i, source, v, code, v, code)
        )
        return True
    cmp = (
        int(code) - int(old["cc"])
        if code and old["cc"]
        else compare_versions(v, old["current"])
    )
    if cmp > 0:
        c.execute(
            "UPDATE versions SET current=?,cc=? WHERE id=? AND source=?",
            (v, code, i, source),
        )
        alert(c, i, "版本更新", v + (" · " + code if code else ""))
    elif cmp == 0 and code and not old["cc"]:
        c.execute(
            "UPDATE versions SET cc=?,bc=CASE WHEN base=current THEN ? ELSE bc END WHERE id=? AND source=?",
            (code, code, i, source),
        )
    return True


def acknowledge(c, i, seq):
    if c.execute("SELECT 1 FROM alerts WHERE id=? AND seq>?", (i, seq)).fetchone():
        return False
    c.execute("UPDATE versions SET base=current,bc=cc WHERE id=?", (i,))
    c.execute("UPDATE alerts SET done=1 WHERE id=?", (i,))
    c.execute("UPDATE games SET pending=0 WHERE id=?", (i,))
    return True
