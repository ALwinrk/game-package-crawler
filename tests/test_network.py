from unittest.mock import AsyncMock
from types import SimpleNamespace
import pytest
from backend.core import network, orchestrator as o, cache
from backend.models.schemas import ApkInfo
from backend.scrapers.google_play import GooglePlayScraper


def test_clash_port_changes(monkeypatch):
    state = {"https": "http://127.0.0.1:7897"}
    monkeypatch.setattr(
        network.request, "getproxies_registry", lambda: state, raising=False
    )
    monkeypatch.setattr(
        network.request, "proxy_bypass_registry", lambda host: False, raising=False
    )
    monkeypatch.setattr(network, "get_settings", lambda: SimpleNamespace(proxy=""))
    for url in [
        "https://apkcombo.com",
        "https://apkpure.net",
        "https://play.google.com",
    ]:
        assert network.proxy_for(url) == state["https"]
        assert network.browser_proxy(url)["server"] == state["https"]
    state["https"] = "http://127.0.0.1:9999"
    assert network.proxy_for("https://apkvision.org") == state["https"]
    assert network.proxy_for("http://127.0.0.1:8000") is None
    assert "secret" not in network.display(
        "https://apkcombo.com", "http://user:secret@localhost:7897"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("query", [o.query_fast, o.query_slow, o.query_single])
async def test_recompare_and_network_change(monkeypatch, query):
    monkeypatch.setattr(cache, "get_scraper_cache", lambda c=cache.ScraperCache(): c)
    monkeypatch.setattr(network, "proxy_for", lambda url: None)
    pkg = "org.test.sample"
    fetch = AsyncMock(return_value={"a": ApkInfo("a", pkg, version="2.0.0")})
    monkeypatch.setattr(o, "_fetch_scrapers", fetch)
    a = await query(pkg, "1.0.0")
    b = await query(pkg, "3.0.0")
    assert a.compare_status != b.compare_status and fetch.await_count == 1
    monkeypatch.setattr(network, "proxy_for", lambda url: "http://127.0.0.1:7897")
    await query(pkg)
    assert fetch.await_count == 2
    assert (await query("invalid input")).error


@pytest.mark.asyncio
async def test_google_language_fallback(monkeypatch):
    def fetch(pkg, cookies, lang, country):
        if lang == "zh":
            raise RuntimeError("404")
        return {"version": "1.2.3", "title": "Demo"}

    s = GooglePlayScraper()
    monkeypatch.setattr(s, "_gp_fetch", fetch)
    result = await s.fetch("org.test.demo")
    assert result.ok and result.version == "1.2.3"


def test_google_transport(monkeypatch):
    from curl_cffi import requests
    from importlib import import_module

    module = import_module("google_play_scraper.features.app")
    monkeypatch.setattr(network, "proxy_for", lambda url: "http://127.0.0.1:7897")

    def fake(url, **kw):
        assert "org.test.demo" in url and kw["proxy"] == "http://127.0.0.1:7897"
        return SimpleNamespace(status_code=200, text="demo")

    monkeypatch.setattr(requests, "get", fake)
    monkeypatch.setattr(module, "parse_dom", lambda **kw: kw)
    assert GooglePlayScraper()._gp_fetch("org.test.demo", None)["dom"] == "demo"
