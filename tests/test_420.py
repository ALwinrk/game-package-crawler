import asyncio
import os
import time
from pathlib import Path
from urllib.parse import urlsplit
import pytest
from backend.core import bridge, orchestrator
from backend.config import Settings
from backend.db import database as db
from backend.api.routes import panel_page
from backend.cron import update_tracker as tracker


@pytest.mark.asyncio
async def test_queue(monkeypatch):
    sent = []

    class Dummy:
        async def send_json(self, job):
            sent.append((job["url"], time.monotonic()))
            bridge.queue[job["id"]]["future"].set_result("ok")

    for k in ["workers", "paused", "queue", "finished"]:
        monkeypatch.setattr(bridge, k, {})
    monkeypatch.setattr(bridge, "session", Dummy())
    cfg = Settings()
    cfg.page_gap = 0.04
    cfg.detail_gap = 0.09
    monkeypatch.setattr(bridge, "get_settings", lambda: cfg)
    base = "https://apkpure.net/"
    jobs = [
        bridge.load(base + "cn/a", "list", 3),
        bridge.load(base + "b", "detail", 4),
        bridge.load(base + "c", "search", 0),
    ] * 1
    jobs.extend(bridge.load(base + "c", "search", 0) for _ in range(1000))
    await asyncio.gather(*jobs)
    assert [url[-1] for url, t in sent] == ["c", "a", "b"]
    assert sent[1][1] - sent[0][1] >= 0.039 and sent[2][1] - sent[1][1] >= 0.089
    bridge.paused["apkpure.net"] = time.monotonic() + 100
    with pytest.raises(PermissionError):
        await bridge.load(base, "search")
    assert not bridge.queue
    print("QUEUE 1003 requests ->", len(sent), "pages")


@pytest.mark.asyncio
async def test_many_jobs(monkeypatch):
    peak = 0

    async def no_wait():
        pass

    async def fake(pkg, *args):
        nonlocal peak
        peak = max(peak, len(asyncio.all_tasks())) if pkg.endswith("000") else peak
        await asyncio.sleep(0)
        return pkg

    monkeypatch.setattr(orchestrator, "query_fast", fake)
    monkeypatch.setattr(bridge, "pace_batch", no_wait)
    names = [("org.example.g" + str(i), None, None) for i in range(50000)]
    start = time.perf_counter()
    result = await orchestrator.query_batch(names * 2)
    assert len(result) == 50000 and result[-1] == names[-1][0] and peak < 40
    print(
        "BATCH 100000 -> 50000, sampled tasks",
        peak,
        "seconds",
        round(time.perf_counter() - start, 3),
    )


@pytest.mark.asyncio
async def test_sqlite_50k(tmp_path, monkeypatch):
    db.close_db()
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "perf.db")
    db.init_db()
    monkeypatch.setattr(
        tracker, "get_settings", lambda: Settings(panel_max_items=50000)
    )
    rows = [
        dict(
            package_name=f"org.game.p{i}",
            app_name=f"Game {i}",
            version_name="1.2",
            updated_at="2026-12-21",
        )
        for i in range(50000)
    ]
    start = time.perf_counter()
    await tracker.save_incremental("apkpure", rows)
    mid = time.perf_counter()
    data = panel_page("apkpure", 500)
    end = time.perf_counter()
    assert (
        data["total"] == 50000
        and len(data["items"]) == 100
        and data["items"][-1]["package_name"] == "org.game.p0"
    )
    assert panel_page("apkpure", q="GAME 49999")["total"] == 1
    await tracker.save_incremental("apkpure", rows[:100])
    assert panel_page("apkpure", 500)["items"][-1]["id"] == data["items"][-1]["id"]
    print(
        "DB insert 50k seconds",
        round(mid - start, 3),
        "page 500 ms",
        round((end - mid) * 1000, 2),
    )
    db.close_db()


@pytest.mark.skipif(not os.getenv("TEST_CHROMIUM"), reason="needs browser")
def test_large_panel():
    from playwright.sync_api import sync_playwright

    dist = Path("frontend/dist")
    data = {
        "apkpure": [
            dict(
                app_name=f"Game {i}",
                package_name=f"org.game.p{i}",
                version_name="2.1",
                updated_at="2026-12-20",
                icon_url="",
                detail_url="",
            )
            for i in range(50000)
        ]
    }

    def handle(route):
        path = urlsplit(route.request.url).path
        if path == "/":
            return route.fulfill(path=dist / "index.html", content_type="text/html")
        if path.startswith("/assets/"):
            return route.fulfill(
                path=dist / "assets" / Path(path).name,
                content_type="text/javascript" if path.endswith(".js") else "text/css",
            )
        return route.fulfill(
            json={"/api/ready": {"status": "ready"}, "/api/daily-updates": data,"/api/fetch":{"package":"org.demo.p52","results":{},"compare_status":"not_found"}}.get(
                path, {}
            )
        )

    with sync_playwright() as pw:
        with pw.chromium.launch(executable_path=os.environ["TEST_CHROMIUM"]) as b:
            page = b.new_page(viewport={"width": 1580, "height": 950})
            page.set_default_timeout(25000)
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.route("**/*", handle)
            start = time.perf_counter()
            page.goto("http://127.0.0.1:8000/")
            page.locator(".viewport.virtual .game").first.wait_for()
            load = time.perf_counter() - start
            counts = []
            for w in [1580, 960, 430]:
                page.set_viewport_size(dict(width=w, height=950))
                page.wait_for_timeout(250)
                page.locator(".viewport").evaluate("v=>v.scrollTop=v.scrollHeight")
                page.wait_for_function(
                    "Array.from(document.querySelectorAll('.game .name')).some(n=>n.textContent==='Game 49999')"
                )
                counts.append(page.locator(".game").count())
                assert 0 < counts[-1] <= 60
            inp = page.get_by_placeholder("筛选游戏名或包名")
            start = time.perf_counter()
            inp.fill("org.game.p45321")
            page.wait_for_function(
                "document.querySelectorAll('.game').length===1 && document.querySelector('.game .name').textContent==='Game 45321'"
            )
            print(
                "UI 50k load s",
                round(load, 2),
                "end DOM counts",
                counts,
                "filter ms",
                round(1000 * (time.perf_counter() - start), 1),
            )
            # Restore an interrupted local batch, append one row and check pagination.
            page.evaluate("""async ()=>{
                const db=await new Promise((resolve,reject)=>{
                  const r=indexedDB.open('game-package-batch',1)
                  r.onsuccess=()=>resolve(r.result)
                  r.onerror=reject
                })
                const tx=db.transaction('items','readwrite'),s=tx.objectStore('items')
                const names=Array.from({length:53},(_,i)=>'org.demo.p'+i)
                s.put({names,mode:'fast',expected:{},live:false},0)
                for(let i=0;i<52;i++)s.put({package:names[i],results:{},compare_status:'not_found'},i+1)
                await new Promise(r=>tx.oncomplete=r)
                db.close()
            }""")
            data['apkpure']=[]
            page.reload()
            page.locator('#tab-search').click()
            page.get_by_text('恢复上次排查',exact=False).click()
            page.wait_for_function("document.querySelectorAll('.result-table').length===50")
            page.locator('#pane-search .btn-next').click()
            page.wait_for_function("document.querySelectorAll('.result-table').length===3")
            assert not errors, errors


@pytest.mark.asyncio
async def test_excel_resume(tmp_path, monkeypatch):
    from backend.batch.manager import BatchManager, BatchTask
    from backend.models.schemas import FetchResult, ApkInfo, CompareStatus
    from backend.api.routes import _read_excel
    import openpyxl, io

    db.close_db()
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "res.db")
    db.init_db()
    stream = io.BytesIO()
    book = openpyxl.Workbook()
    book.active.append(["Note", "package", "version_name"])
    for version in ("1", "2", "2"):
        book.active.append(["keep", "org.test.pkg", version])
    book.save(stream)
    packages, col, *_ = _read_excel(stream.getvalue())
    task = BatchTask("demo", "demo.xlsx", packages, stream.getvalue(), col + 1)
    first = FetchResult(
        package="org.test.pkg",
        compare_status=CompareStatus.MATCHED,
        results={"APKCombo": ApkInfo("APKCombo", "org.test.pkg", version="1")},
    )
    mgr = BatchManager()
    mgr.checkpoint(task, [0], first)
    calls = []

    async def fake(pkg, v, c):
        calls.append(v)
        return FetchResult(package=pkg, compare_status=CompareStatus.OLDER)

    async def fast():
        pass

    monkeypatch.setattr(bridge, "pace_batch", fast)
    monkeypatch.setattr(orchestrator, "query_fast", fake)
    await mgr.enqueue(task)
    await mgr.run(task)
    assert task.restored == 1 and calls == ["2"] and task.completed == 3
    rows = list(openpyxl.load_workbook(mgr.export_to_excel(task)).active.values)
    assert [r[rows[0].index("对比状态")] for r in rows[1:]] == [
        "已匹配",
        "版本较旧",
        "版本较旧",
    ]
    assert mgr.restore(task) == {}
    mgr._cleanup_temp(task)
    db.close_db()


def test_upgrade_settings(tmp_path):
    cfg = tmp_path / "settings.json"
    cfg.write_text('{"cache_ttl_seconds":300,"update_check_interval":900}')
    settings = Settings.from_json(str(cfg))
    assert settings.cache_ttl_seconds == settings.update_check_interval == 1800
    cfg.write_text('{"page_gap":8,"update_check_interval":900}')
    assert Settings.from_json(str(cfg)).update_check_interval == 900
