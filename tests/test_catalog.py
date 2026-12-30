import pytest
from bs4 import BeautifulSoup
from backend.core.catalog import (
    package_from_url,
    listings,
    metadata,
    vision_package,
    exact_link,
)
from backend.cron import update_tracker as t
from backend.db import database as db


def test_package():
    assert package_from_url("/zh/game/org.example.game/?x=1") == "org.example.game"
    assert package_from_url("/zh/category/game/") is None
    assert package_from_url("/a/com..bad") is None
    assert not exact_link('<a href="/x/com.foo.pro">Pro</a>', "pure", "com.foo")


def test_pure():
    html = """<div data-dt-app="jp.co.demo"><a href="/cn/game/jp.co.demo"><img data-src="/a.jpg" alt="赛车"></a>
              <span class="apk-date">Update: 2026年12月21日</span>
              <div class="info-sdk"><span>1.2.3</span> by Demo</div></div>"""
    (row,) = t._parse_apkpure_html(html)
    assert (row["updated_at"], row["version_name"], row["app_name"]) == (
        "2026-12-21",
        "1.2.3",
        "赛车",
    )
    assert row["icon_url"] == "https://apkpure.net/a.jpg"


COMBO = """<main><a href="/zh/fgo-english/com.aniplex.fategrandorder.en/?a=1"><p>FGO English</p><p>50 M+</p></a>
<a class="l_item" href="/zh/a/io.demo.game/"><span class="name">Alpha</span></a>
<a href="https://example.org/x/com.foo/">other</a><a href="/zh/a/io.demo.game/">dup</a></main>"""


def test_combo():
    rows = t._parse_apkcombo_html(COMBO)
    assert [i["package_name"] for i in rows] == [
        "com.aniplex.fategrandorder.en",
        "io.demo.game",
    ]
    assert rows[0]["download_count"] == "50 M+"
    with pytest.raises(ValueError):
        t._parse_apkcombo_html("<div>unavailable</div>")


def test_vision():
    html = """<a class="apk-games-card" href="/games/racing/blur-136511/">
    <span class="apk-games-card__title">Blur</span><span class="apk-games-card__version">v2</span></a>
    <a href="/apps/video/movie-123/">App</a>"""
    (row,) = listings(html, "vision")
    assert row["app_name"] == "Blur" and row["version_name"] == "v2"
    doc = BeautifulSoup(
        """<script type="application/ld+json">{"@graph":[{"softwareVersion":"2.5","dateModified":"2026-12-21"}]}</script>
    <a href="https://play.google.com/store/apps/details?hl=en&amp;id=net.demo.game">Play</a>""",
        "html.parser",
    )
    assert vision_package(doc) == "net.demo.game"
    assert metadata(doc)["softwareVersion"] == "2.5"
    assert (
        vision_package(
            BeautifulSoup(
                '<td class="appinfo-package-name">org.demo.game</td>', "html.parser"
            )
        )
        == "org.demo.game"
    )


@pytest.fixture
def tempdb(tmp_path, monkeypatch):
    db.close_db()
    monkeypatch.setattr(db, "DB_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(t, "STATUS", {})
    db.init_db()
    yield
    db.close_db()


@pytest.mark.asyncio
async def test_preserve_and_recover(tempdb, monkeypatch):
    async def valid(url):
        return COMBO

    async def blocked(url):
        raise PermissionError("HTTP 403")

    async def noop(*args):
        pass

    monkeypatch.setattr(t, "enrich", noop)
    monkeypatch.setattr(t, "_fetch_page", valid)
    await t.update_once(True, ["apkcombo_trending"])
    assert t.STATUS["apkcombo_trending"]["new"] == 2
    monkeypatch.setattr(t, "_fetch_page", blocked)
    for _ in range(3):
        await t.update_once(False, ["apkcombo_trending"])
    assert await t.is_circuit_open("apkcombo_trending")
    assert len(t._load_existing_packages("apkcombo_trending")) == 2
    monkeypatch.setattr(t, "_fetch_page", valid)
    await t.update_once(True, ["apkcombo_trending"])
    assert await t.is_circuit_open("apkcombo_trending")
    assert await t.is_circuit_open("apkcombo_new")
    with db.get_connection() as c:
        c.execute("UPDATE daily_updates_circuit_breaker SET open_until='2000-01-01T00:00:00'")
    await t.update_once(True, ["apkcombo_trending"])
    assert not await t.is_circuit_open("apkcombo_trending")
    assert t.STATUS["apkcombo_trending"]["new"] == 0


@pytest.mark.asyncio
async def test_pending(tempdb, monkeypatch, vision_clock):
    async def page(url):
        if url.endswith("updated/"):
            return '<a href="/games/racing/blur-136511/">Blur</a>'
        return "<h1>Blur</h1>"

    monkeypatch.setattr(t, "_fetch_page", page)
    await t.update_once(False, ["apkvision_updated"])
    assert t.STATUS["apkvision_updated"]["pending"] == 1

    async def real(url):
        return (
            await page(url)
            if url.endswith("updated/")
            else '<div class="appinfo-package-name">net.blur.game</div>'
        )

    monkeypatch.setattr(t, "_fetch_page", real)
    await t.update_once(False, ["apkvision_updated"])
    assert t._load_existing_packages("apkvision_updated") == {"net.blur.game"}


def test_windows_proxy(monkeypatch):
    import urllib.request, sys

    monkeypatch.setattr(urllib.request,"getproxies_registry",lambda:{},raising=False)
    monkeypatch.setattr(urllib.request, "proxy_bypass", lambda host: False)
    monkeypatch.setattr(
        urllib.request, "getproxies", lambda: {"https": "http://localhost:7897"}
    )
    assert t.panel_proxy("https://apkpure.net", "") == "http://localhost:7897"
    assert (
        t.panel_proxy("https://apkpure.net", "http://localhost:9000")
        == "http://localhost:9000"
    )


@pytest.mark.asyncio
async def test_timeout_retry(monkeypatch):
    from unittest.mock import AsyncMock
    from types import SimpleNamespace

    monkeypatch.setattr(
        t, "get_settings", lambda: SimpleNamespace(retry_times=1, retry_delay=1)
    )
    mock = AsyncMock(side_effect=[TimeoutError(), "list"])
    monkeypatch.setattr(t, "_fetch_page", mock)
    assert await t.fetch_listing("https://apkcombo.com/") == "list"
    assert mock.await_count == 2
    mock = AsyncMock(side_effect=PermissionError("403"))
    monkeypatch.setattr(t, "_fetch_page", mock)
    with pytest.raises(PermissionError):
        await t.fetch_listing("https://apkpure.net/")
    assert mock.await_count == 1


def test_http_errors(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(
        t.requests,
        "get",
        lambda *a, **kw: SimpleNamespace(status_code=403, text="Forbidden"),
    )
    with pytest.raises(PermissionError, match="403"):
        t._read("https://apkpure.net/")

    def timeout(*a, **kw):
        raise t.requests.exceptions.Timeout("timeout", 28)

    monkeypatch.setattr(t.requests, "get", timeout)
    with pytest.raises(TimeoutError, match="超时"):
        t._read("https://apkcombo.com/")


def test_lazy_card_artwork():
    html="""<a class="nu-category-app" href="/zh/demo/org.game/" title="Demo">
        <img src="/placeholder.png"><picture><source data-srcset="//apkcombo.com/img/demo.webp 1x, /big.webp 2x">
        <img src="data:image/png;base64,abcd"></picture></a>"""
    assert listings(html,"combo")[0]["icon_url"]=="https://apkcombo.com/img/demo.webp"

@pytest.mark.asyncio
@pytest.mark.parametrize("source", t.VISION)
async def test_three_beijing_dates(tempdb, source, monkeypatch):
    import json
    from types import SimpleNamespace
    from backend.api.routes import _daily_snapshot
    from backend import artwork
    monkeypatch.setattr(artwork, "cached", lambda p:False)
    c = db.get_connection()
    days = [c.execute("SELECT date('now','+8 hours',?)",(f"-{i} days",)).fetchone()[0] for i in range(4)]
    def row(i, day):
        return dict(app_name=str(i), package_name=f"org.demo.g{i}", detail_url=f"https://apkvision.org/games/{i}/",updated_at=day)
    for start in range(0, 510, 170):
        await t.save_incremental(source, [row(i,days[i%3]) for i in range(start,start+170)])
    await t.save_updates(source,[row(510,None),row(511,days[3])])
    response = _daily_snapshot(SimpleNamespace(headers={}),source,60)
    items = json.loads(response.body)[source]
    assert {i["app_name"] for i in items} == {str(i) for i in range(511)}

@pytest.mark.asyncio
async def test_retired_combo(tempdb, monkeypatch):
    from backend.api.routes import _parse_sources
    from fastapi import HTTPException
    assert t.SOURCES[:2] == t.VISION
    assert "apkcombo" not in t.SOURCES and not list(t.endpoints("apkcombo"))
    assert _parse_sources({"sources":["apkcombo","apkcombo_new"]}) == ["apkcombo_new"]
    with pytest.raises(HTTPException):
        _parse_sources({"sources":["apkcombo"]})
    await t.update_once(True,["apkcombo"])
    assert not t.STATUS


@pytest.fixture
def vision_clock(monkeypatch):
    from backend.cron import vision_scan as v
    from types import SimpleNamespace
    clock = [1000.0]
    async def wait(seconds):
        clock[0] += seconds
    monkeypatch.setattr(v, "time", SimpleNamespace(monotonic=lambda:clock[0]))
    monkeypatch.setattr(v.asyncio, "sleep", wait)
    monkeypatch.setattr(v, "_last", 0)
    monkeypatch.setattr(v, "_blocked_until", 0)
    monkeypatch.setattr(t.get_settings(),"auto_collect",True)
    return clock


def vision_card(i,age):
    from backend.cron.fixed import ZONE
    d = t.datetime.now(ZONE).date()-t.timedelta(days=age)
    return f'<a href="/games/demo-{i}/"><h2>Demo {i}</h2><time datetime="{d}">date</time><span class="version">v1.0</span></a>'


@pytest.mark.asyncio
@pytest.mark.parametrize("source",t.VISION)
async def test_vision_backfill_incremental(tempdb,vision_clock,monkeypatch,source):
    from backend.cron import vision_scan as v
    root = next(t.endpoints(source))[1]
    calls=[]
    pages = {root:vision_card(1,0)+f'<a rel="next" href="{root}page/2/">Next</a>',
             root+"page/2/":vision_card(2,3)+vision_card(3,2)+'<a href="../3/">3</a>',
             root+"page/3/":vision_card(4,4)+'<a href="../4/">4</a>'}
    async def fetch(url):
        calls.append((url,vision_clock[0]))
        return pages[url]
    monkeypatch.setattr(t,"_fetch_page",fetch)
    token=t.bridge.automatic.set(True)
    try:
        await t.update_once(False,[source])
        assert [i[0] for i in calls]==list(pages)
        assert all(b[1]-a[1]>=12 for a,b in zip(calls,calls[1:]))
        assert len(t._load_existing_packages(source))==2
        assert v.state(source)["complete"]
        calls.clear()
        await t.update_once(False,[source])
        assert len(calls)==1
        pages[root]=vision_card(5,0)+pages[root]
        calls.clear()
        await t.update_once(False,[source])
        assert len(calls)==2 and len(t._load_existing_packages(source))==3
    finally:
        t.bridge.automatic.reset(token)


@pytest.mark.asyncio
async def test_vision_cooldown_resume(tempdb,vision_clock,monkeypatch):
    from backend.cron import vision_scan as v
    source=t.VISION[0]
    root=next(t.endpoints(source))[1]
    calls=[]
    async def fetch(url):
        calls.append(url)
        if url.endswith("3/"):
            if len(calls)==3:
                raise PermissionError("HTTP 429")
            return vision_card(3,5)
        n=2 if url.endswith("2/") else 1
        return vision_card(n,0)+f'<a href="{root}page/{n+1}/" rel="next">Next</a>'
    monkeypatch.setattr(t,"_fetch_page",fetch)
    token=t.bridge.automatic.set(True)
    try:
        await t.update_once(False,[source])
        assert len(calls)==3 and len(t._load_existing_packages(source))==2
        assert all([await t.is_circuit_open(s) for s in t.VISION])
        assert not v.state(source).get("complete")
        with db.get_connection() as c:
            c.execute("UPDATE daily_updates_circuit_breaker SET open_until='2000-01-01T00:00:00'")
        vision_clock[0]+=100000
        await t.update_once(False,[source])
        assert calls[3:]==[root,root+"page/3/"] and v.state(source)["complete"]
    finally:
        t.bridge.automatic.reset(token)


@pytest.mark.asyncio
async def test_vision_repeat_page(tempdb,vision_clock,monkeypatch):
    from backend.cron import vision_scan as v
    source=t.VISION[1]
    root=next(t.endpoints(source))[1]
    assert not v.pagination('<a rel="next" href="https://example.org/games/page/2/">Next</a>',root,root,1)[0]
    calls=[]
    async def fetch(url):
        calls.append(url)
        return vision_card(1,1)+'<a href="?paged=2">2</a>'
    monkeypatch.setattr(t,"_fetch_page",fetch)
    token=t.bridge.automatic.set(True)
    try:
        await t.update_once(False,[source])
        assert calls==[root,root+"?paged=2"]
        assert "重复页" in t.STATUS[source]["warning"]
        assert not v.state(source).get("complete")
    finally:
        t.bridge.automatic.reset(token)


@pytest.mark.asyncio
async def test_vision_undated_does_not_complete(tempdb,vision_clock,monkeypatch):
    from backend.cron import vision_scan as v
    source=t.VISION[0]
    root=next(t.endpoints(source))[1]
    async def fetch(url):
        if url==root:
            return '<a href="/games/demo-11/">No date</a><a href="?page=2">2</a>'
        if url.endswith("?page=2"):
            return vision_card(12,4)
        return "<h1>No date</h1>"
    monkeypatch.setattr(t,"_fetch_page",fetch)
    token=t.bridge.automatic.set(True)
    try:
        await t.update_once(False,[source])
        assert "日期待确认" in t.STATUS[source]["warning"]
        assert not v.state(source).get("complete")
        assert len(t._load_existing_packages(source))==1
    finally:
        t.bridge.automatic.reset(token)
