import asyncio
from datetime import datetime
import pytest
from backend import news, hot, news_feed as feed


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(hot, "DB", tmp_path / "test.db")
    hot.init()
    news.init()


def test_hours():
    assert [
        h for h in range(24) if news.slot(datetime(2026, 1, 1, h)).endswith(f"-{h:02}")
    ] == [9, 11, 13, 15, 17]
    assert not news.slot(datetime(2026, 1, 1, 18, 31))


def test_headlines():
    assert news.classify("《新作》開放預約 預定明年正式上線")[1] == "预约"
    assert news.classify("《星》將於明日登場") is None
    assert news.classify("Wing It launches on January 3")[1] == "即将上线"
    assert news.classify("Wing It is now available on Android") == (
        "Wing It",
        "上线报道",
    )
    assert (
        feed.extract(
            "GameKee", '<a class="news-item" href="/12.html">《闪电指令》开放预约</a>'
        )[0].title
        == "《闪电指令》开放预约"
    )


def test_save(db):
    now = datetime.now()

    def save(rows, site="GameKee"):
        return news.save({site: ("HTTP", 10, rows, "")}, now, "test")

    item = ("A", "预约", "a", "https://example.com","Android","未知")
    assert not save([item])
    assert not save([], "Gematsu")
    assert news.done("test")
    assert not save([item], "Gematsu")
    assert save([("A", "上线报道", "b", "url","Android","未知")]) == ["预约转上线报道 · A"]
    with hot.db() as c:
        c.execute(
            "INSERT INTO games(k,name,res,pkg) VALUES('wingit','Wing It',1,'com.test.game')"
        )
    new = [("Wing It", "上线报道", "c", "url"), ("B", "首次公开", "d", "url","PC","未知")]
    assert save(new) == ["预约转上线报道 · Wing It", "发现新游 · B"]
    assert not save(new)
    assert news.listing()["events"][1]["pkg"] == "com.test.game"
    assert len(news.listing()["events"]) == 3


@pytest.mark.asyncio
async def test_concurrent(db, monkeypatch):
    async def collect():
        await asyncio.sleep(0.03)
        return {}

    monkeypatch.setattr(news, "collect", collect)
    assert await asyncio.gather(news.run(), news.run()) == [True, False]


@pytest.mark.asyncio
async def test_fallback(db, monkeypatch):
    async def get(client, url):
        if "gamekee" in url:
            return ""
        if "soft-launch-mobile-games" in url:
            return ""
        return "".join(
            f'<a class="item" href="/{i}.html">普通游戏新闻标题{i}</a>'
            for i in range(12)
        )

    def read(self, site, *args):
        assert site == feed.GK
        raise TimeoutError

    monkeypatch.setattr(feed, "get", get)
    monkeypatch.setattr(feed.Renderer, "read", read)
    monkeypatch.setattr(
        feed,
        "extract",
        lambda site, html, *args: (
            [
                feed.Article(
                    "https://" + news.SITES[site] + "/" + str(i),
                    "普通游戏新闻标题",
                    "",
                    True,
                )
                for i in range(100)
            ]
            if html
            else []
        ),
    )
    result = await news.collect()
    assert len(result) == 5 and "TimeoutError" in result["GameKee"][3]
    assert result[feed.GNN][1] == 100


@pytest.mark.parametrize(
    "title,expected",
    [
        (
            "ReStory lets you rebuild and revamp forgotten electronics, out now on mobile",
            "ReStory",
        ),
        (
            "Pocket Noob brings the viral sensation to mobile in this virtual pet sim, out now",
            "Pocket Noob",
        ),
    ],
)
def test_descriptive_launch(title, expected):
    assert news.classify(title) == (expected, "上线报道")


@pytest.mark.parametrize(
    "title,state",
    [
        ("《米利亚沙地》实机首曝！首测火热开启中", "测试"),
        ("全新二次元新游《阿索拉》公开设定", "首次公开"),
        ("《星》於日本推出", "上线报道"),
        ("《星》預定2027年1月正式上線", "即将上线"),
        ("Gigabash Mobile lets you fight as it arrives on iOS", "上线报道"),
        ("ReStory now available for iOS, Android", "上线报道"),
        ("《星》今日上線，雙平台同步開放", "上线报道"),
    ],
)
def test_status(title, state):
    assert news.classify(title)[1] == state


def test_body():
    text = feed.body_text("<article><p>本作已正式公開 CBT 封測招募網站。</p></article>")
    assert news.classify("《天下布喵》團隊專訪", text) == ("天下布喵", "测试")
    assert feed.scopes("《星》日本双平台", "") == [("Android", "日本"), ("iOS", "日本")]


def test_scoped(db):
    now = datetime.now()

    def save(site, events):
        return news.save({site: ("HTTP", 20, events, "")}, now, "")

    save(feed.GK, [])
    save(feed.GM, [])
    row = ("星", "预约", "title", "url", "Android", "日本")
    assert len(save(feed.GK, [row])) == 1
    assert not save(feed.GM, [row])
    launch = ("星", "上线报道", "title", "url", "Android", "日本")
    assert "预约转上线" in save(feed.GM, [launch])[0]
    assert (
        len(save(feed.GK, [launch[:-1] + ("韩国",), launch[:-2] + ("iOS", "日本")]))
        == 1
    )
    assert len(news.listing()["events"]) == 1
    news.init()
    assert not save(feed.GK, [launch])


def test_cached_tail():
    rows = [feed.Article(str(i), "abcdef", "", "") for i in range(9)]
    hist = {r.url: r.fp for r in rows}
    assert feed.settled(rows, hist)
    rows[-1].title = "changed"
    assert not feed.settled(rows, hist)


@pytest.mark.asyncio
async def test_incremental_two_rounds(db, monkeypatch):
    calls = []

    async def fake(client, url):
        calls.append(url)
        if url == feed.SOFT:
            return '<div class="body-copy"><h3>Soft Test</h3><ul><li>Platform: iOS</li></ul></div>'
        if url.endswith("/article"):
            return "<article><p>開發團隊首次公開 Android 手機遊戲，今日正式開放全球 CBT 封測招募，歡迎參加。</p></article>"
        return "first"

    def extract(site, html, *args):
        prefix = "https://" + news.SITES[site]
        return [feed.Article(prefix + "/article", "《星空》團隊專訪", "", True)] + [
            feed.Article(f"{prefix}/{i}", "普通资讯标题", "", True) for i in range(99)
        ]

    monkeypatch.setattr(feed, "extract", extract)
    monkeypatch.setattr(feed, "get", fake)
    report = await feed.scan()
    assert not news.save(report, datetime.now(), "")
    assert sum(u.endswith("/article") for u in calls) == 5
    assert any(
        r["name"] == "星空" and r["state"] == "测试" for r in news.listing()["events"]
    )
    calls.clear()
    again = await feed.scan()
    assert all(not s["fresh"] and not s["details"] for s in again.stats.values())
    assert not news.save(again, datetime.now(), "")
    assert not any(u.endswith("/article") for u in calls)


def test_sections():
    assert (
        feed.extract(
            feed.GK,
            '<a class="item" href="/1.html"><div class="title">《星空》正式亮相</div>昨天</a>',
        )[0].title
        == "《星空》正式亮相"
    )
    assert not feed.extract(
        feed.GK,
        '<a class="item" href="https://other.invalid/1.html">《星空》正式亮相</a>',
    )
    assert (
        len(
            feed.extract(
                feed.GNN,
                '<div class="GN-lbox2F"><div class="platform-mobile"></div><a href="/detail.php?sn=123">《星空》正式推出</a></div>',
            )
        )
        == 1
    )

def test_merge_platforms_and_aliases(db):
    rows=[("A","预约","Android","a","Android","日本","com.test.a"),
          ("别名","预约","PC","b","PC","中国大陆","com.test.a"),
          ("A","测试","Android","c","Android","韩国","com.test.b"),
          ("苹果","测试","iOS","d","iOS","日本","")]
    news.save({feed.PG:("HTTP",4,rows,"")},datetime.now(),"")
    items=news.listing()["events"]
    assert len(items)==2
    assert next(x for x in items if x["pkg"]=="com.test.a")["platform"]=="安卓、PC"
    assert news.listing()["sites"][0]["hits"]==2
    assert feed.detail_data('<article><a href="https://play.google.com/store/apps/details?id=com.test.a">Play</a></article>')[1]=="com.test.a"

def test_hot_icons_and_package(db,monkeypatch):
    import sqlite3
    from backend import hot_api
    db2=sqlite3.connect(":memory:")
    db2.execute("CREATE TABLE daily_updates(package_name,icon_url,fetched_at)")
    monkeypatch.setattr(hot_api,"get_connection",lambda:db2)
    with hot.db() as c:
        c.executemany("INSERT INTO games(name,k,pkg) VALUES(?,?,?)",[(x,x,"com.game.demo") for x in ("甲","乙")])
    hot_api.store_icon("com.game.demo",'<meta property="og:image" content="https://play-lh.googleusercontent.com/icon">')
    result=hot_api.listing()
    assert result["total"]==1 and result["items"][0]["icon"].endswith("/icon")
    hot_api.action(result["items"][0]["id"],{"op":"pause"})
    with hot.db() as c:assert c.execute("SELECT SUM(paused) FROM games").fetchone()[0]==2

def test_news_destinations(db):
    html='<article><a href="https://play.google.com/store/apps/details?id=org.test.a">Android</a><a href="https://studio.example/game">游戏官网</a><a href="javascript:void(0)">官网</a></article>'
    _,pkg,play,official=feed.detail_data(html)
    assert official=="https://studio.example/game" and play.endswith("id=org.test.a")
    with hot.db() as c:
        c.execute("INSERT INTO games(name,k,pkg,icon) VALUES('Demo','demo',?,'https://example.org/icon')",(pkg,))
    report=feed.Report()
    report[feed.GK]=("HTTP",1,[("Demo","预约","title","url","Android","日本",pkg)],"")
    report.destinations["url"]=(play,official)
    news.save(report,datetime.now(),"")
    item=news.listing()["events"][0]
    assert item["icon"].endswith("/icon") and item["play"]==play and item["official"]==official
    assert not item["lookup"]


def test_local_match_445(db,monkeypatch):
    import sqlite3
    from backend.db import database
    local=sqlite3.connect(":memory:")
    monkeypatch.setattr(database,"get_connection",lambda:local)
    local.execute("CREATE TABLE daily_updates(app_name,package_name,icon_url,fetched_at)")
    local.executemany("INSERT INTO daily_updates VALUES(?,?,'https://example.org/i',1)",
                      [("银城:序章"," org.Game.One "),("Twin","org.a"),("Twin","org.b"),("Runner","org.run")])
    rows=[(n,"预约","Android and PC",n,"Android","未知","") for n in ("銀城：序章","Twin","Runner 3")]
    news.save({feed.GK:("HTTP",3,rows,"")},datetime.now(),"")
    items={r["name"]:r for r in news.listing()["events"]}
    game=items["銀城：序章"]
    assert game["icon"] and game["lookup"].endswith("org.Game.One")
    assert game["platform"]=="安卓、PC"
    assert not items["Twin"]["pkg"] and not items["Runner 3"]["pkg"]
    assert not feed.detail_data('<article><a href="https://x.com/demo">官网</a></article>')[3]
    assert feed.detail_data('<article><a href="https://example.org">Official Homepage</a></article>')[3]


@pytest.mark.asyncio
async def test_news_isolation_446(db,monkeypatch):
    import socket
    import aiohttp
    calls=[]
    def render(*args):
        pytest.fail("connection errors must not trigger rendering")
    async def fetch(client,url):
        calls.append(url)
        if "gematsu" in url:raise ValueError("HTTP 403")
        raise aiohttp.ClientConnectorError(None,socket.gaierror(-2,"DNS"))
    monkeypatch.setattr(feed,"get",fetch)
    monkeypatch.setattr(feed.Renderer,"read",render)
    result=await feed.scan([feed.GM,feed.GNN])
    assert len(calls)==2 and "DNS" in result[feed.GNN][3]
    now=datetime.now(news.ZONE)
    news.save(result,now,"")
    assert feed.GM not in news.enabled("") and feed.GNN in news.enabled("")
    with hot.db() as c:
        assert c.execute("SELECT until FROM news_guard WHERE site=?",(feed.GM,)).fetchone()[0]==int(now.timestamp())+21600
    news.save({feed.GM:result[feed.GM]},now,"")
    with hot.db() as c:
        assert c.execute("SELECT until FROM news_guard WHERE site=?",(feed.GM,)).fetchone()[0]==int(now.timestamp())+86400
    news.pause(feed.GNN,True)
    assert not news.enabled(feed.GNN)
    news.pause(feed.GNN,False)
    assert news.enabled(feed.GNN)==[feed.GNN]


@pytest.mark.asyncio
async def test_local_art_446(db,monkeypatch):
    from backend import artwork,hot_api
    from PIL import Image
    import io
    raw=io.BytesIO()
    Image.new("RGB",(512,512)).save(raw,"PNG")
    data=artwork.decode(raw.getvalue())
    assert Image.open(io.BytesIO(data)).size==(144,144)
    assert not artwork.allowed("https://apkvision.org.evil.test/x")
    calls=[]
    async def fake(url):
        calls.append(url)
        return data
    monkeypatch.setattr(artwork,"sources",lambda pkg:["https://apkvision.org/demo.png"])
    monkeypatch.setattr(artwork,"fetch_image",fake)
    monkeypatch.setattr(artwork.get_settings(),"icon_cache_mb",5)
    assert await asyncio.gather(artwork.load("a.Demo"),artwork.load("a.demo"))==[data,data]
    assert len(calls)==1
    with hot.db() as c:
        c.executemany("INSERT INTO games(name,k,pkg,paused) VALUES(?,?,?,?)",[(str(i),str(i),f"test.a{i}",int(i==1)) for i in range(1,9)])
    rows=hot_api.fill_targets(list(range(1,9)))
    assert len(rows)==5 and all(not r["paused"] for r in rows)


def test_four_html_448():
    pages=[
        ("www.gamekee.com/news",'<a class="item" href="/100.html"><div class="title">《月亮》Android 首测开启</div></a>'),
        ("news.gamebase.com.tw/news/newslist?type=mobile&page=1",'<div class="newsListWords"><a href="/news/detail/100">《月亮》Android 正式推出</a><a class="intro" href="/news/detail/100">another title</a></div>'),
        ("gnn.gamer.com.tw/?k=4",'<div class="GN-lbox2F"><a href="/detail.php?sn=12">《月亮》Android 預約開跑</a></div>'),
        ("www.gematsu.com/platforms/mobile/page/1",'<main><article><h2><a href="/2026/12/moon">Moon launches today for Android</a></h2></article></main><aside><a href="/2026/12/skip">Skip launches today</a></aside>')]
    for addr,body in pages:
        site,articles,events=feed.offline("<!-- saved from url=(0030)https://"+addr+" -->"+body)
        assert len(articles)==1 and len(events)==1
    assert news.classify("Bringer ‘Mobile Tech Alpha’ for Android set for January 2027")==("Bringer","测试")
    with pytest.raises(ValueError):
        feed.offline("<!-- saved from url=(0030)https://invalid.example/news -->")


@pytest.mark.asyncio
async def test_shared_artwork_451(db,monkeypatch):
    import sqlite3
    from types import SimpleNamespace
    from backend import artwork as a
    from PIL import Image
    import io
    local=sqlite3.connect(":memory:",check_same_thread=False)
    local.execute("CREATE TABLE daily_updates(id,source,package_name,detail_url,icon_url,fetched_at)")
    local.executemany("INSERT INTO daily_updates VALUES(?,?,?,?,?,1)",[
        (1,"apkcombo_new","org.Game","","https://apkcombo.com/1.png"),
        (2,"apkpure","org.game","","https://image-eo.winudf.com/2.png"),
        (3,"apkvision_new","@url","url","https://apkvision.org/3.png")])
    monkeypatch.setattr(a,"get_connection",lambda:local)
    monkeypatch.setattr(a.get_settings(),"icon_cache_mb",5)
    monkeypatch.setattr(a,"blocked",{})
    raw=io.BytesIO()
    Image.new("RGB",(48,48)).save(raw,"PNG")
    calls=[]
    async def download(url):
        calls.append(url)
        return raw.getvalue()
    monkeypatch.setattr(a,"fetch_image",download)
    req=SimpleNamespace(headers={"host":"127.0.0.1:8000","x-hot":"1"})
    assert len({r["key"] for r in a.inspect_catalog()})==2
    assert (await a.fill_item(1,req))["ok"]
    assert (await a.fill_item(2,req))["ok"]
    assert calls==["https://image-eo.winudf.com/2.png"]
    assert sum(not r["reason"] for r in a.inspect_catalog())==2
    p=a.path("org.game")
    p.write_bytes(b"corrupt")
    assert not a.cached(p)
    a.remember(p,"HTTP 429")
    assert not (await a.fill_item(1,req))["ok"]
    assert len(calls)==1
    assert (await a.fill_item(3,req))["ok"]
    assert a.cached(a.path(a.pending_key("url")))
    assert a.describe(asyncio.TimeoutError())=="图片请求超时"


@pytest.mark.asyncio
async def test_reuse_list_pixels_452(db,monkeypatch):
    import io,base64,time
    from backend import artwork as a
    from backend.core.catalog import listings
    from PIL import Image
    monkeypatch.setattr(a.get_settings(),"icon_cache_mb",5)
    monkeypatch.setattr(a,"blocked",{"apkcombo.com":time.time()+60})
    target=a.path("org.demo.game")
    assert not await a.load("org.demo.game",known=["https://apkcombo.com/image.png"])
    assert not target.with_suffix(".err").exists()
    a.remember(target,"ValueError")
    img=io.BytesIO()
    Image.new("RGB",(80,80),"blue").save(img,"WEBP")
    data=base64.b64encode(img.getvalue()).decode()
    rows=listings(f'<a class="nu-category-app" href="/zh/demo/org.demo.game/"><img src="/image.png" data-local-thumb="{data}">Demo</a>',"combo")
    a.save_list_images(rows)
    assert a.cached(target) and not a.failure(target)
    assert "_thumb" not in rows[0]


@pytest.mark.asyncio
async def test_rss_after_restriction(db,monkeypatch):
    calls=[]
    with hot.db() as c:
        c.executemany("INSERT INTO news_guard(site,strikes) VALUES(?,2)",[(feed.GNN,),(feed.GM,)])
    async def response(client,url):
        calls.append(url)
        link="https://gnn.gamer.com.tw/detail.php?sn=123" if "gamer.com" in url else "https://www.gematsu.com/2026/12/demo"
        return f"<rss><channel><item><title>Demo launches for Android</title><link>{link}</link><description>Android</description></item></channel></rss>"
    monkeypatch.setattr(feed,"get",response)
    report=await feed.scan([feed.GNN,feed.GM])
    assert set(calls)==set(feed.RSS.values()) and len(calls)==2
    assert all(report[s][:2]==("RSS",1) for s in feed.RSS)


def test_icon_db_460(db,monkeypatch):
    from backend import artwork as a
    import io,sqlite3,base64
    from PIL import Image
    from types import SimpleNamespace
    monkeypatch.setattr(a,"_store_db",None)
    monkeypatch.setattr(a.get_settings(),"icon_cache_mb",5)
    local=sqlite3.connect(":memory:")
    monkeypatch.setattr(a,"get_connection",lambda:local)
    first=a.path("org.A")
    first.parent.mkdir(exist_ok=True)
    Image.new("RGB",(96,96),"green").save(first)
    second=a.path("org.B")
    second.write_bytes(first.read_bytes())
    a.path("org.invalid").write_bytes(b"damaged")
    a.remember(a.path("org.fail"),"HTTP 403")
    req=SimpleNamespace(headers={"host":"127.0.0.1:8000","x-hot":"1"})
    a.migrate()
    try:
        a.migrate()
        assert a.metrics(req)["blobs"]==1 and a.metrics(req)["keys"]==2
        first.unlink()
        assert a.failure(a.path("org.fail"))=="HTTP 403"
        assert not a.cached(a.path("org.invalid"))
        data=a.batch_images(req,["org.a","org.B","org.none"])
        assert len(data)==2 and data["org.a"]==data["org.B"]
        assert Image.open(io.BytesIO(base64.b64decode(data["org.a"].split(",")[1]))).size==(96,96)
        assert a.local_bytes(first)
        assert a.current().db.execute("pragma integrity_check").fetchone()[0]=="ok"
    finally:
        a.current().close()
        local.close()
