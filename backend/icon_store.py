"""Local artwork only. Content-addressed blobs and bounded, batched reads."""
import hashlib
import io
import sqlite3
import threading
import time
from collections import OrderedDict
from PIL import Image


class IconStore:
    def __init__(self, file):
        self.file=file
        self.lock=threading.RLock()
        self.mem=OrderedDict()
        self.bytes=0
        self.db=sqlite3.connect(file,check_same_thread=False,timeout=3)
        self.db.executescript("""
        PRAGMA journal_mode=WAL;
        PRAGMA synchronous=NORMAL;
        PRAGMA foreign_keys=ON;
        CREATE TABLE IF NOT EXISTS images(h TEXT PRIMARY KEY,b BLOB NOT NULL);
        CREATE TABLE IF NOT EXISTS icons(k TEXT PRIMARY KEY,h TEXT REFERENCES images(h),stamp INTEGER);
        CREATE INDEX IF NOT EXISTS icon_refs ON icons(h);
        CREATE INDEX IF NOT EXISTS icon_age ON icons(stamp);
        CREATE TABLE IF NOT EXISTS errors(k TEXT PRIMARY KEY,reason TEXT,expires INTEGER);
        CREATE TABLE IF NOT EXISTS legacy(k TEXT PRIMARY KEY,stamp INTEGER);
        """)
        self.keys={r[0] for r in self.db.execute("SELECT k FROM icons")}
        self.size=self.db.execute("SELECT coalesce(sum(length(b)),0) FROM images").fetchone()[0]

    def close(self):
        with self.lock:self.db.close()

    def batch(self,keys):
        with self.lock:
            result={}
            missing=[]
            for k in dict.fromkeys(keys):
                if k in self.mem:
                    self.mem.move_to_end(k)
                    result[k]=self.mem[k]
                elif k in self.keys:missing.append(k)
            for i in range(0,len(missing),128):
                group=missing[i:i+128]
                query="SELECT k,b,h FROM icons JOIN images USING(h) WHERE k IN ("+",".join("?"*len(group))+")"
                for k,b,h in self.db.execute(query,group):
                    if hashlib.sha256(b).hexdigest()!=h:
                        self.keys.discard(k)
                        continue
                    result[k]=self.mem[k]=b
                    self.bytes+=len(b)
                    while self.bytes>12*1024*1024 or len(self.mem)>512:
                        self.bytes-=len(self.mem.popitem(last=False)[1])
            return result

    def save(self,items,limit):
        if not limit or not items:return
        with self.lock:
            size=self.size
            added=set()
            removed=set()
            with self.db as db:
                for k,b,stamp in items:
                    h=hashlib.sha256(b).hexdigest()
                    if db.execute("INSERT OR IGNORE INTO images VALUES(?,?)",(h,b)).rowcount:
                        size+=len(b)
                    old=db.execute("SELECT h FROM icons WHERE k=?",(k,)).fetchone()
                    db.execute("INSERT OR REPLACE INTO icons VALUES(?,?,?)",(k,h,time.time_ns()))
                    if old and old[0]!=h and not db.execute("SELECT 1 FROM icons WHERE h=?",old).fetchone():
                        size-=db.execute("SELECT length(b) FROM images WHERE h=?",old).fetchone()[0]
                        db.execute("DELETE FROM images WHERE h=?",old)
                    db.execute("DELETE FROM errors WHERE k=?",(k,))
                    if stamp:db.execute("INSERT OR REPLACE INTO legacy VALUES(?,?)",(k,stamp))
                    added.add(k)
                while size>limit:
                    row=db.execute("SELECT h,length(b) FROM icons JOIN images USING(h) ORDER BY stamp LIMIT 1").fetchone()
                    if not row:break
                    h,n=row
                    removed.update(x[0] for x in db.execute("SELECT k FROM icons WHERE h=?",(h,)))
                    db.execute("DELETE FROM icons WHERE h=?",(h,))
                    db.execute("DELETE FROM images WHERE h=?",(h,))
                    size-=n
            self.size=size
            self.keys.update(added)
            self.keys.difference_update(removed)
            for k in added|removed:self.bytes-=len(self.mem.pop(k,b""))

    def error(self,k,reason=None,expires=None):
        with self.lock,self.db as db:
            if reason:
                db.execute("INSERT OR REPLACE INTO errors VALUES(?,?,?)",(k,reason,expires))
            row=db.execute("SELECT reason FROM errors WHERE k=? AND expires>?",(k,time.time())).fetchone()
            return row[0] if row else ""

    def migrated(self):
        with self.lock:return dict(self.db.execute("SELECT k,stamp FROM legacy"))


def compact(data):
    with Image.open(io.BytesIO(data),formats=["PNG"]) as im:
        if min(im.size)<16 or max(im.size)>4096:raise ValueError("invalid size")
        im.thumbnail((144,144))
        output=io.BytesIO()
        im.convert("RGBA").save(output,"WEBP",quality=88,method=2)
        webp=output.getvalue()
        return webp if len(webp)<len(data) or len(data)>131072 else data
