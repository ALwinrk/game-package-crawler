import pytest
from bs4 import BeautifulSoup
from backend.core import catalog, storefront as shop, bridge
from backend.models.schemas import ApkInfo
from backend.cron import update_tracker as tracker
from backend.db import database as db


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    db.close_db()
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "local.db")
    db.init_db()
    yield
    db.close_db()


def test_vision_panels():
    def panel(key, version):
        return f'<section id="home-{key}"><a class="apk-browse-card" href="/games/demo-123/"><span class="apk-browse-card__title">Game</span><span class="apk-browse-card__version">{version}</span></a></section>'

    html = (
        panel("games-updated", "vRC23")
        + panel("games-newest", "v1.2.0 fix")
        + panel("apps-updated", "v9.0")
    )
    for src, v in [("apkvision_new", "v1.2.0 fix"), ("apkvision_updated", "vRC23")]:
        (row,) = catalog.listings(catalog.vision_home(html, src), "vision")
        assert row["version_name"] == v and row["app_name"] == "Game"
    assert catalog.vision_version("vmain.81") == "vmain.81"


@pytest.mark.asyncio
async def test_vision_date(monkeypatch):
    (row,) = tracker.parse_rows(
        '<a href="/games/demo-123/"><span class="main-news-title">Game</span><span class="main-news-cat">23 Dec 2026</span></a>',
        "vision",
    )
    assert row["version_name"] == "" and row["updated_at"] == "2026-12-23"

    async def page(url):
        return '<span class="ver-top-version ver-top-edition">Full</span><span class="ver-top-version">v1.0.046</span>'

    monkeypatch.setattr(tracker, "_fetch_page", page)
    await tracker.enrich(row, "vision")
    assert row["version_name"] == "v1.0.046"
    assert not tracker.date_of("0001-11-30")


def test_clean_legacy(isolated):
    conn = db.get_connection()
    for src, pkg, version in [
        ("apkvision_updated", "org.demo", "23 Dec 2026"),
        ("apkvision_new", "org.new", "v1.0"),
    ]:
        conn.execute(
            "INSERT INTO daily_updates(source,package_name,version_name) VALUES(?,?,?)",
            (src, pkg, version),
        )
        conn.execute(
            "INSERT INTO panel_history(source,pkg,version) VALUES(?,?,?)",
            (src, pkg, version),
        )
    conn.commit()
    db.init_db()
    assert dict(
        conn.execute("SELECT package_name,version_name FROM daily_updates")
    ) == {"org.demo": "", "org.new": "v1.0"}
    assert conn.execute("SELECT count(*) FROM panel_history").fetchone()[0] == 1


@pytest.mark.asyncio
async def test_title_exact(isolated, monkeypatch):
    pkg = "com.HoYoverse.hkrpgoversea"
    results = {
        "Google Play": ApkInfo(
            "Google Play", pkg, app_name="游戏", english_title="Game Test"
        )
    }
    monkeypatch.setattr(bridge, "session", object())

    async def load(url, kind):
        root = "https://apkpure.net/" + ("cn/" if "/cn/" in url else "")
        detail = root + "example/" + pkg
        if kind == "search":
            assert pkg not in url
            return (
                url,
                f'<div class="search-result-container"><div class="apk-list"><a class="apk-item" href="{detail}.beta"></a><a class="apk-item" data-dt-pkg="{pkg}" href="{detail}"></a></div></div>',
            )
        return (
            url,
            f'<link rel="canonical" href="{detail}"><h1>Game Test</h1><span class="app-version-name">4.8.0</span>',
        )

    monkeypatch.setattr(bridge, "load", load)
    for source in ["APKPure", "APKPure 国际"]:
        results[source] = ApkInfo(
            source, pkg, listing="待确认", error="当前结果无完整包名匹配，未确认收录"
        )
    await shop.supplement(results, pkg)
    assert all(results[s].version == "4.8.0" for s in ("APKPure", "APKPure 国际"))
    assert "/cn/" not in results["APKPure 国际"].detail_url


@pytest.mark.asyncio
async def test_combo_date_rotation_and_history(isolated, monkeypatch):
    markup = (
        "<main>"
        + "".join(
            f'<a class="nu-category-app" href="/zh/game/org.item.app{i}/"><strong>Game {i}</strong><span class="nu-category-version">1.2</span></a>'
            for i in range(5)
        )
        + "</main>"
    )
    seen = []

    async def listing(url, rank):
        return markup

    async def detail(url, kind, rank=None):
        seen.append(url)
        return (
            url,
            f'<link rel="canonical" href="{url}"><div class="ak-app-name">Game</div><p class="ak-id__meta"><bdi>1.2</bdi><time datetime="2026-12-22T06:00:00+00:00">yesterday</time></p>',
        )

    monkeypatch.setattr(shop, "shared_page", listing)
    monkeypatch.setattr(bridge, "load", detail)
    for i in range(2):
        rows = await shop.panel("apkcombo_trending", {}, False)
        await tracker.save_incremental("apkcombo_trending", rows)
    assert len(seen) == len(set(seen)) == 5
    assert all(r["updated_at"] == "2026-12-22" for r in rows)

    async def blocked(*a):
        raise PermissionError("HTTP 403")

    monkeypatch.setattr(bridge, "load", blocked)
    info = await shop.search("APKCombo", "org.item.app0")
    assert info.listing == "历史记录" and not info.ok and "403" in info.error


def test_icon_and_selector():
    (row,) = catalog.listings(
        '<a class="nu-category-app" href="/zh/demo/org.game/"><img data-lazy-src="https://example.org/demo.png" src="data:image/png;base64,abcd">Game</a>',
        "combo",
    )
    assert row["icon_url"] == "https://example.org/demo.png"


@pytest.mark.skipif(
    not __import__("os").getenv("TEST_CHROMIUM"), reason="Chromium required"
)
def test_game_icons_and_layout():
    import os
    from pathlib import Path
    from playwright.sync_api import sync_playwright

    dist = Path("frontend/dist")
    if not (dist / "index.html").is_file():
        pytest.skip("frontend needs npm run build")
    item = dict(
        app_name="Demo",
        package_name="org.game.test",
        version_name="1.0",
        detail_url="https://apkpure.net/demo/org.game.test",
        updated_at="2026-12-22",
        icon_url="https://img.example/missing.png",
    )
    data = dict(
        apkpure=[item],
        apkpure_intl=[{**item, "icon_url": "https://img.example/ok.png"}],
    )

    def handle(route):
        from urllib.parse import urlsplit

        path = urlsplit(route.request.url).path
        if path == "/":
            return route.fulfill(path=dist / "index.html", content_type="text/html")
        if path.startswith("/assets/"):
            return route.fulfill(
                path=dist / "assets" / Path(path).name,
                content_type="text/javascript" if path.endswith(".js") else "text/css",
            )
        if path == "/missing.png":
            return route.fulfill(status=404, body="")
        if path == "/ok.png":
            return route.fulfill(
                content_type="image/svg+xml",
                body='<svg xmlns="http://www.w3.org/2000/svg" width="48" height="48"><rect width="48" height="48" fill="green"/></svg>',
            )
        return route.fulfill(
            json={"/api/ready": {"status": "ready"}, "/api/daily-updates": data}.get(
                path, {}
            )
        )

    with sync_playwright() as pw:
        b = pw.chromium.launch(executable_path=os.environ["TEST_CHROMIUM"])
        try:
            page = b.new_page()
            page.route("**/*", handle)
            page.goto("http://127.0.0.1:8000/")
            page.wait_for_function(
                "document.querySelector('.game img')?.naturalWidth===48", timeout=10000
            )
            assert page.locator(".game .name").count() == 1
            for w in [1440, 960, 680, 390]:
                page.set_viewport_size(dict(width=w, height=910))
                assert page.locator(".game time").inner_text() == "2026-12-22"
                assert page.locator(".game").evaluate(
                    "e=>e.scrollWidth<=e.clientWidth+1"
                )
        finally:
            b.close()
