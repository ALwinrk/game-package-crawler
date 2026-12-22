import os
import pytest
from backend.core import combo, browser_manager, catalog
from backend.scrapers import apkcombo
from backend.cron import update_tracker as tracker

URL = "https://apkcombo.com/zh/sample/net.demo.game/"
DETAIL = (
    '<link rel="canonical" href="'
    + URL
    + '"><h1>Sample</h1><span class="version">2.96.1 (420)</span>'
)
LIST = '<a class="l_item" href="/zh/sample/net.demo.game/"><span class="name">Sample</span> 2.96.1 XAPK 20 MB</a>'


def test_identity():
    assert combo.parse_detail(URL, DETAIL, "net.demo.game") == (
        "2.96.1",
        "420",
        "Sample",
    )
    for wrong in (URL.replace("game", "game2"), "https://example.com/a/net.demo.game/"):
        with pytest.raises(ValueError):
            combo.parse_detail(wrong, DETAIL, "net.demo.game")
    with pytest.raises(ValueError):
        combo.parse_detail(
            URL, DETAIL.replace("net.demo.game", "org.other"), "net.demo.game"
        )
    (row,) = catalog.listings(LIST, "combo")
    assert (row["package_name"], row["version_name"]) == ("net.demo.game", "2.96.1")


@pytest.mark.parametrize(
    "status,html", [(403, LIST), (429, LIST), (200, "<title>Just a moment...</title>")]
)
def test_block(status, html):
    with pytest.raises(PermissionError):
        combo.check_response(status, html)


@pytest.mark.asyncio
async def test_lookup(monkeypatch):
    monkeypatch.setattr(apkcombo, "cached_link", lambda *_: "")

    async def fake(url, kind):
        if kind == "search":
            return url, LIST.replace("game", "game2") + LIST
        assert url == URL
        return url, DETAIL

    monkeypatch.setattr(apkcombo, "render", fake)
    info = await apkcombo.ApkcomboScraper().fetch("net.demo.game")
    assert info.ok and info.version_code == "420"
    assert not (await apkcombo.ApkcomboScraper().fetch("net.demo")).ok


@pytest.mark.asyncio
@pytest.mark.skipif(
    not os.environ.get("TEST_CHROMIUM"), reason="requires installed Chromium"
)
async def test_real_chromium_dynamic_dom(monkeypatch):
    """Actual Chromium, deterministic JS fixtures. No requests to third parties."""
    mgr = browser_manager.BrowserManager()
    monkeypatch.setattr(
        browser_manager, "get_chromium_executable", lambda: os.environ["TEST_CHROMIUM"]
    )
    monkeypatch.setattr(browser_manager, "browser_proxy", lambda url: None)
    monkeypatch.setattr(combo, "get_browser_manager", lambda: mgr)
    monkeypatch.setattr(apkcombo, "cached_link", lambda *_: "")
    monkeypatch.setattr(combo, "_cooldown", {})
    original = mgr.new_page

    async def new_page(url):
        page, sem = await original(url)

        async def respond(route):
            markup = DETAIL if url == URL else LIST
            await route.fulfill(
                status=200,
                content_type="text/html",
                body=f"<html><body><script>setTimeout(()=>document.body.innerHTML=`{markup}`,180)</script></body></html>",
            )

        await page.context.route("**/*", respond)
        return page, sem

    monkeypatch.setattr(mgr, "new_page", new_page)
    try:
        rows = tracker._parse_apkcombo_html(
            await tracker._fetch_page("https://apkcombo.com/zh/category/game/")
        )
        assert rows[0]["version_name"] == "2.96.1"
        await tracker.enrich(rows[0], "combo")
        assert rows[0]["version_code"] == "420"
        info = await apkcombo.ApkcomboScraper().fetch("net.demo.game")
        assert info.ok and info.version == "2.96.1" and info.version_code == "420"
        assert not mgr._browser.contexts
    finally:
        await mgr.stop()
