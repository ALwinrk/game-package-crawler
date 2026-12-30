"""SQLite 数据库连接 + 建表."""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path


DB_DIR = Path("./data")
DB_PATH = DB_DIR / "crawler.db"

_local = threading.local()


def get_connection() -> sqlite3.Connection:
    """获取当前线程的 SQLite 连接（线程安全）."""
    if not hasattr(_local, "conn") or _local.conn is None:
        DB_DIR.mkdir(parents=True, exist_ok=True)
        _local.conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
        _local.conn.row_factory = sqlite3.Row
        _local.conn.execute("PRAGMA journal_mode=WAL")
        _local.conn.execute("PRAGMA synchronous=NORMAL")
        _local.conn.execute("PRAGMA foreign_keys=ON")
    else:
        # v2.8.1: 检测连接是否已被外部关闭 (如 update_tracker 的 _sync() 关闭后)
        try:
            _local.conn.execute("SELECT 1")
        except (sqlite3.ProgrammingError, sqlite3.InterfaceError):
            _local.conn = None
            return get_connection()
    return _local.conn


def init_db() -> None:
    """创建所有表."""
    conn = get_connection()

    # 记忆化表
    conn.execute("""
        CREATE TABLE IF NOT EXISTS user_history (
            package_name TEXT PRIMARY KEY,
            version_code TEXT,
            version_name TEXT,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # 下载任务表
    conn.execute("""
        CREATE TABLE IF NOT EXISTS download_tasks (
            id TEXT PRIMARY KEY,
            url TEXT NOT NULL,
            package_name TEXT,
            version TEXT,
            arch TEXT,
            abi_source TEXT DEFAULT '',
            save_path TEXT NOT NULL,
            total_size INTEGER DEFAULT 0,
            downloaded_size INTEGER DEFAULT 0,
            status TEXT DEFAULT 'pending',
            retry_count INTEGER DEFAULT 0,
            error TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    for col, col_type in [("abi_source", "TEXT DEFAULT ''"), ("retry_count", "INTEGER DEFAULT 0")]:
        try:
            conn.execute(f"ALTER TABLE download_tasks ADD COLUMN {col} {col_type}")
        except sqlite3.OperationalError:
            pass

    # 批量任务表
    conn.execute("""
        CREATE TABLE IF NOT EXISTS batch_tasks (
            id TEXT PRIMARY KEY,
            filename TEXT,
            total_rows INTEGER DEFAULT 0,
            completed_rows INTEGER DEFAULT 0,
            status TEXT DEFAULT 'pending',
            result_path TEXT,
            error TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # v2.8.1: 每日更新面板
    conn.execute("""
        CREATE TABLE IF NOT EXISTS daily_updates (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source TEXT NOT NULL,
            app_name TEXT,
            icon_url TEXT DEFAULT '',
            detail_url TEXT DEFAULT '',
            package_name TEXT NOT NULL,
            download_count TEXT DEFAULT '',
            version_name TEXT,
            version_code TEXT DEFAULT '',
            updated_at TIMESTAMP,
            fetched_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    # v2.8.2: 兼容旧表 — 新增列
    for col, col_type in [
        ("vision_no_pkg","INTEGER NOT NULL DEFAULT 0"),
        ("icon_url", "TEXT DEFAULT ''"),
        ("detail_url", "TEXT DEFAULT ''"),
        ("download_count", "TEXT DEFAULT ''"),
    ]:
        try:
            conn.execute(f"ALTER TABLE daily_updates ADD COLUMN {col} {col_type}")
        except sqlite3.OperationalError:
            pass  # 列已存在, SQLite 不支持 IF NOT EXISTS
    old=next((row for row in conn.execute("PRAGMA index_list('daily_updates')") if row[1]=="idx_source_package"),None)
    if old and not old[2]:conn.execute("DROP INDEX idx_source_package")
    conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_source_package
        ON daily_updates(source, package_name)
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS daily_updates_circuit_breaker (
            source TEXT PRIMARY KEY,
            consecutive_failures INTEGER DEFAULT 0,
            last_failure_time TIMESTAMP,
            is_open BOOLEAN DEFAULT 0,
            open_until TIMESTAMP
        )
    """)

    conn.executescript("""
        CREATE TABLE IF NOT EXISTS excel_checkpoint(digest TEXT,idx INTEGER,payload TEXT,saved TEXT DEFAULT CURRENT_TIMESTAMP,PRIMARY KEY(digest,idx));
        CREATE INDEX IF NOT EXISTS idx_daily_sort ON daily_updates(source,COALESCE(updated_at,date(fetched_at)) DESC,id DESC);
        CREATE INDEX IF NOT EXISTS idx_daily_artwork ON daily_updates(lower(trim(package_name)),fetched_at DESC);
        CREATE INDEX IF NOT EXISTS idx_daily_package ON daily_updates(package_name,source);
        CREATE INDEX IF NOT EXISTS idx_daily_url ON daily_updates(source,detail_url);
        CREATE TABLE IF NOT EXISTS verified_details(source TEXT,pkg TEXT,url TEXT,name TEXT,version TEXT,modified TEXT,checked TEXT DEFAULT CURRENT_TIMESTAMP,PRIMARY KEY(source,pkg));
        CREATE TABLE IF NOT EXISTS detail_attempts(source TEXT,pkg TEXT,checked TEXT DEFAULT CURRENT_TIMESTAMP,PRIMARY KEY(source,pkg));
        CREATE TABLE IF NOT EXISTS chrome_links(source TEXT,pkg TEXT,url TEXT,PRIMARY KEY(source,pkg));
        CREATE TABLE IF NOT EXISTS discoveries(pkg TEXT PRIMARY KEY,first_seen TEXT DEFAULT CURRENT_TIMESTAMP);
        INSERT OR IGNORE INTO discoveries(pkg,first_seen)
        SELECT package_name,min(fetched_at) FROM daily_updates WHERE package_name NOT LIKE '@%' GROUP BY package_name;
        CREATE TABLE IF NOT EXISTS panel_history(source TEXT,pkg TEXT,version TEXT,seen TEXT DEFAULT CURRENT_TIMESTAMP,PRIMARY KEY(source,pkg,version));
    """)
    from backend.core.catalog import vision_key
    links={}
    for link,pkg in conn.execute("SELECT detail_url,package_name FROM daily_updates WHERE source IN ('apkvision_new','apkvision_updated') AND package_name NOT LIKE '@%' AND package_name!=''"):
        key=vision_key(link)
        if key:links.setdefault(key,set()).add(pkg)
    for item,link in conn.execute("SELECT id,detail_url FROM daily_updates WHERE source IN ('apkvision_new','apkvision_updated') AND package_name LIKE '@%'").fetchall():
        matches=links.get(vision_key(link),set())
        pkg=(next(iter(matches)) if len(matches)==1 else "")
        if pkg:
            conn.execute("UPDATE OR IGNORE daily_updates SET package_name=? WHERE id=?",(pkg,item))
    # Remove only dates accidentally saved as Vision versions by earlier releases.
    from backend.core.catalog import VISION_DATE
    conn.create_function("bad_vision_version",1,lambda text:int(bool(VISION_DATE.fullmatch((text or "").strip()))))
    conn.execute("UPDATE daily_updates SET version_name='',version_code='' WHERE source LIKE 'apkvision%' AND bad_vision_version(version_name)")
    conn.execute("DELETE FROM panel_history WHERE source LIKE 'apkvision%' AND bad_vision_version(version)")
    conn.execute("UPDATE daily_updates SET updated_at=NULL WHERE updated_at LIKE '0001-%'")
    conn.commit()



def close_db() -> None:
    """关闭数据库连接."""
    if hasattr(_local, "conn") and _local.conn:
        _local.conn.close()
        _local.conn = None
