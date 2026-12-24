"""Synthetic markup only. No external page or local user profile is required."""

import asyncio
import json
import os
from pathlib import Path

import pytest
from backend.core import bridge, storefront as shop
from backend.db import database as db
from backend.cron import update_tracker as tracker

PKG = "org.demo.game"
ROOT = "https://apkpure.net/cn/"
URL = ROOT + "demo/" + PKG
SEARCH = f'''<a href="{URL}">suggestion</a><div class="search-result-container"><div class="apk-list">
<a class="apk-item" data-dt-pkg="{PKG}.beta" href="{URL}.beta"></a>
<a class="apk-item" data-dt-pkg="{PKG}" href="{URL}">Game</a></div></div>'''
DETAIL = (
    f'<link rel="canonical" href="{URL}"><h1>Game</h1><script type="application/ld+json">'
    + json.dumps({"@graph": [{"url": URL, "softwareVersion": "1.2.3", "name": "Game"}]})
    + '</script><div data-dt-package-name="org.other" data-dt-version_code="123"></div>'
)


@pytest.fixture
def database(tmp_path, monkeypatch):
    db.close_db()
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "sqlite")
    monkeypatch.setattr(bridge, "paired", tmp_path / "chrome.key")
    db.init_db()
    yield
    db.close_db()


def test_strict():
    assert shop.search_link(SEARCH, "pure", PKG) == URL
    with pytest.raises(ValueError):
        shop.search_link(
            SEARCH.replace('data-dt-pkg="' + PKG + '"', 'data-dt-pkg="org.other"'),
            "pure",
            PKG,
        )
    with pytest.raises(ValueError):
        shop.read_detail(URL, DETAIL.replace(URL, URL + ".beta"), "pure", PKG)
    assert shop.read_detail(URL, DETAIL, "pure", PKG)["version_code"] is None
    assert shop.search_link('<div class="akx-empty">0</div>', "combo", PKG) == ""
    assert not bridge.allowed("https://apkpure.net.evil.example/")


def test_sections():
    html = '<main><section class="ak-sec"><div><h2>最新发布</h2></div><a class="ak-tile" href="/zh/demo/org.demo.game/"><b class="ak-tile__n">Merge</b></a></section></main>'
    rows = tracker.parse_rows(shop.section(html, "apkcombo_new"), "combo")
    assert len(rows) == 1 and rows[0]["app_name"] == "Merge"
    with pytest.raises(ValueError):
        shop.section(html, "apkcombo")
    with pytest.raises(ValueError):
        shop.section('<div class="dt-pre-register-games"></div>', "apkpure")


@pytest.mark.asyncio
async def test_search_index(database, monkeypatch):
    visited = []

    async def load(url, kind):
        visited.append(url)
        return url, SEARCH if kind == "search" else DETAIL

    monkeypatch.setattr(bridge, "load", load)
    for _ in range(2):
        info = await shop.search("APKPure", PKG)
        assert info.listing == "已收录" and info.version == "1.2.3"
    assert visited == [ROOT + "search?q=" + PKG, URL, URL]
    info = await shop.search("APKPure 国际", PKG)
    assert not info.ok and visited[-1] == "https://apkpure.net/search?q=" + PKG


@pytest.mark.asyncio
async def test_discovery(database):
    from backend.api.routes import daily_updates
    from starlette.requests import Request

    for version in ("1", "2", "2"):
        await tracker.save_incremental(
            "apkpure_intl",
            [dict(package_name=PKG, version_name=version, updated_at="2026-12-22")],
        )
    result = await daily_updates(Request({"type": "http", "headers": []}), None, 20)
    row = json.loads(result.body)["apkpure_intl"][0]
    assert row["versions"] == 2 and row["first_seen"]


@pytest.mark.asyncio
async def test_loopback(database, monkeypatch):
    import uvicorn, websockets
    from fastapi import FastAPI
    import socket

    app = FastAPI()
    app.include_router(bridge.router)

    async def silent(**kw):
        pass

    monkeypatch.setattr(tracker, "update_once", silent)
    bridge.paired.write_text("a" * 48)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="off"))
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        for _ in range(100):
            if server.started:
                break
            await asyncio.sleep(0.02)
        async with websockets.connect(
            f"ws://127.0.0.1:{port}/api/chrome/socket",
            origin="chrome-extension://" + "a" * 32,
        ) as ws:
            await ws.send("a" * 48)
            assert json.loads(await ws.recv())["ready"]
            result = asyncio.create_task(shop.search("APKPure", PKG))
            for kind, html in [("search", SEARCH), ("detail", DETAIL)]:
                j = json.loads(await asyncio.wait_for(ws.recv(), 15))
                assert j["kind"] == kind
                await ws.send(json.dumps(dict(id=j["id"], url=j["url"], html=html)))
            assert (await result).version == "1.2.3"
    finally:
        server.should_exit = True
        await task
        sock.close()


@pytest.mark.skipif(
    not os.getenv("RUN_EXTENSION"), reason="requires full Chromium with extensions"
)
def test_extension(tmp_path):
    from playwright.sync_api import sync_playwright

    ext = Path("ChromeExtension").resolve()
    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            str(tmp_path / "chrome"),
            headless=True,
            executable_path=os.environ["TEST_CHROMIUM"],
            ignore_default_args=["--disable-extensions"],
            args=[f"--disable-extensions-except={ext}", f"--load-extension={ext}"],
        )
        try:
            worker = next(iter(ctx.service_workers), None) or ctx.wait_for_event(
                "serviceworker", timeout=15000
            )
            ctx.route(
                "https://apkpure.net/**",
                lambda route: route.fulfill(content_type="text/html", body=SEARCH),
            )
            # Attach interception to the new tab before the first HTTPS navigation.
            # A tabs.create(url) initial navigation can precede CDP target attachment.
            url = ROOT + "search?q=" + PKG
            with ctx.expect_page() as opened:
                tab_id = worker.evaluate("async()=> (await newTaskTab()).id")
            page = opened.value
            page.goto(url)
            assert page.locator(".apk-list").count()==1
            try:
                result = worker.evaluate(
                    "([id,url])=>readTaskTab({id},url,'search')", [tab_id,url]
                )
                assert "html" in result, result
                assert shop.search_link(result["html"], "pure", PKG) == URL
            finally:
                worker.evaluate("id=>closeTaskTab({id})",tab_id)
        finally:
            ctx.close()


def test_excel_status_columns():
    import openpyxl
    from io import BytesIO
    from backend.batch.manager import BatchManager, BatchTask
    from backend.models.schemas import ApkInfo, FetchResult

    w = openpyxl.Workbook()
    w.active.append(["package", "备注"])
    w.active.append([PKG, "保留"])
    buf = BytesIO()
    w.save(buf)
    t = BatchTask("test", "test.xlsx", [(PKG, None, None)], buf.getvalue())
    sites = ["APKPure", "APKPure 国际", "APKCombo"]
    t.results = [FetchResult(package=PKG, results={
        site: ApkInfo(site, PKG, version=f"1.{i}", listing="已收录")
        for i, site in enumerate(sites)
    })]
    for _ in range(2):
        result = BatchManager.export_to_excel(t)
        headers, values = list(openpyxl.load_workbook(result).active.values)
        assert len(headers) == 8 and values[1] == "保留"
        for i, site in enumerate(sites):
            assert values[headers.index(site+" 排查")] == f"已收录 · 1.{i}"
        t.excel_bytes = result.getvalue()
