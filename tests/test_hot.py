import os
import time
from datetime import date, timedelta

import pytest

from backend import hot as h, hot_sync as sync, hot_api as api

header = [
    "国外游戏",
    "发布平台",
    "语言",
    "是否新游",
    "",
    "下载链接",
    "类型",
    "架构",
    "七天下载量",
]


def row(name, n="", flag="", pkg="org.example.demo"):
    return [
        name,
        "",
        "",
        "" + flag,
        "",
        "https://play.google.com/store/apps/details?id=" + pkg,
        "",
        "",
        n,
    ]


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(h, "DB", tmp_path / "hot.db")
    h.init()


def test_dates():
    assert (
        list(
            h.dates(
                ["12月24日（2） ", "1月2日 (3)", "非日期", "12月30日"],
                date(2026, 12, 24),
            )
        )[-1][1]
        == "2025-12-30"
    )
    assert (
        h.package("https://apkpure.net/cn/demo/com.demo.player/download")
        == "com.demo.player"
    )
    assert not h.package("https://invalid.example/?id=com.demo")
    assert h.interval(dict(day="2020-01-02", n=3000, res=0)) == 86400


def test_hot_rules(isolated):
    sync.save(
        "t",
        "2026-01-01",
        [
            header,
            row("Demo", 101),
            row("电脑版", 900),
            row("PC版", 900),
            row("Demo-PC（27年3.2上线）", "", "预约搭建"),
            row("Demo(PC)", 999),
            row("Other", 100),
            row("预约游戏", "", "预约搭建", "org.demo.reserve"),
            row("新游", "", "是"),
            ["国内游戏"],
            row("x", 200),
        ],
    )
    assert api.listing()["total"] == 2
    assert api.listing(mode="reserve")["total"] == 1
    for i, v in enumerate([99, "", 100, 0, 180], 2):
        for _ in range(2):
            sync.save(str(i), f"2026-01-0{i}", [header, row("Demo", v)])
        assert api.listing(mode="paused")["total"] == int(i == 5)
    assert api.listing(mode="active")["total"] == 1
    with pytest.raises(ValueError):
        sync.save("6", "2026-01-06", [header])
    assert api.listing(mode="active")["total"] == 1


def test_versions(isolated):
    sync.save("d", "2026-12-01", [header, row("Game", 900)])
    with h.db() as c:
        for source, v, code in [
            ("a", "1.2", "10"),
            ("b", "3.0", "50"),
            ("a", "1.1", "9"),
        ]:
            h.observe(c, 1, source, v, code)
        assert not c.execute("select * from alerts").fetchall()
        h.observe(c, 1, "a", "1.2", "11")
        h.observe(c, 1, "a", "1.2", "11")
        assert not h.acknowledge(c, 1, 0)
        assert h.acknowledge(c, 1, 1)
        h.observe(c, 1, "a", "1.3", "12")
    v = api.listing()["items"][0]
    assert v["pending"] and len(v["events"]) == 2 and v["versions"][0]["bc"] == "11"
    api.action(1, {"op": "match", "pkg": "com.other.demo"})
    assert not api.listing()["items"][0]["versions"]


def test_launch():
    sample = '<link rel="canonical" href="https://play.google.com/store/apps/details?id=com.demo.test"><main><h1>Demo</h1><button>Install</button></main>'
    assert api.launch_state(sample, "com.demo.test") == "可安装"
    assert api.launch_state(sample, "com.demo.other") != "可安装"
    assert (
        api.launch_state(sample.replace("Install", "Pre-register"), "com.demo.test")
        == "预约中"
    )
    assert (
        api.launch_state(sample.replace("Demo", "Demo (Early Access)"), "com.demo.test")
        == "测试中"
    )


def test_workbook(isolated, tmp_path, monkeypatch):
    from openpyxl import Workbook

    w = Workbook()
    w.active.title = "非日期"
    w.active.append(header)
    w.active.append(row("ignore", 1000))
    for i in range(3):
        d = date.today() - timedelta(days=i)
        s = w.create_sheet(f"{d.month}月{d.day}日 (2)")
        s.append(header)
        s.append(row("demo", 200))
        s.append(row("sample" + str(i), 100, "预约更新", f"org.demo.sample{i}"))
    monkeypatch.setattr(sync, "book", tmp_path / "test.xlsx")
    monkeypatch.setattr(sync, "status", dict(completed=0, failed=[]))
    w.save(sync.book)
    sync.local(True)
    assert api.listing()["total"] == 4 and sync.status["completed"] == 3


@pytest.mark.asyncio
@pytest.mark.skipif(not os.getenv("TEST_CHROMIUM"), reason="needs Chromium")
async def test_readonly_grid():
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        b = await pw.chromium.launch(executable_path=os.environ["TEST_CHROMIUM"])
        page = await b.new_page()
        await page.set_content(
            """<div class="et-status-sheet-item selected"><div class="sheet-name">12月24日（2） </div></div>
        <div class="name-box"><input class="edit-box" value="A1" onkeydown="if(event.key=='Enter')this.blur()"></div>
        <script>document.addEventListener("copy",e=>{
          e.preventDefault()
          e.clipboardData.setData("text/plain","国外游戏\\t发布平台\\t语言\\t是否新游\\t\\t下载链接\\t类型\\t架构\\t七天下载量\\nDemo\\t\\t\\t\\t\\t\\t\\t\\t199")
        })</script>"""
        )
        rows = await sync.read_tab(page, "12月24日（2） ")
        assert h.parse(rows)["demo"][0] == 199
        await b.close()


def test_100k(isolated):
    start = time.perf_counter()
    batch = []
    for day in range(400):
        rows = [header] + [
            row(f"Demo{day*250+j}", 200 + j, "", f"org.example.game{day*250+j}")
            for j in range(250)
        ]
        batch.append((str(day), (date.today() - timedelta(days=day)).isoformat(), rows))
        if len(batch) == 10:
            sync.save_batch(batch)
            batch = []
    end = time.perf_counter()
    assert api.listing()["total"] == 100000
    assert len(api.listing(page=2000)["items"]) == 50
    assert api.listing(q="Demo99999")["total"] == 1
    assert api.next_jobs()
    print(
        "Hot 100k ingest seconds",
        round(end - start, 3),
        "page+deep+search+queue ms",
        round(1000 * (time.perf_counter() - end), 1),
    )


@pytest.mark.skipif(not os.getenv("TEST_CHROMIUM"), reason="needs built frontend")
def test_panel(isolated):
    from pathlib import Path
    from urllib.parse import urlsplit
    from playwright.sync_api import sync_playwright

    dist = Path("frontend/dist")
    if not (dist / "index.html").exists():
        pytest.skip("build frontend")
    sync.save("d", "2026-12-24", [header, row("Example Demo", 480)])

    def handle(route):
        path = urlsplit(route.request.url).path
        if path == "/":
            return route.fulfill(path=dist / "index.html", content_type="text/html")
        if path.startswith("/assets/"):
            return route.fulfill(
                path=dist / "assets" / Path(path).name,
                content_type="text/javascript" if path.endswith(".js") else "text/css",
            )
        if path.startswith("/api/hot"):
            assert route.request.headers["x-hot"] == "1"
            return route.fulfill(json=api.listing())
        return route.fulfill(json={"status": "ready"} if path == "/api/ready" else {})

    with sync_playwright() as pw:
        with pw.chromium.launch(executable_path=os.environ["TEST_CHROMIUM"]) as b:
            page = b.new_page()
            page.route("**/*", handle)
            page.goto("http://127.0.0.1:8000/#hot")
            page.get_by_text("Example Demo", exact=True).first.wait_for(timeout=10000)
            page.context.grant_permissions(["clipboard-read","clipboard-write"])
            page.locator(".pkg-copy").first.click()
            assert page.evaluate("navigator.clipboard.readText()")=="org.example.demo"
            page.get_by_text("导入 Excel",exact=False).first.click()
            page.get_by_text("全部日期",exact=True).first.wait_for(timeout=5000)
            page.keyboard.press("Escape")
            page.get_by_text("只读同步设置", exact=True).click()
            page.get_by_placeholder("https://www.kdocs.cn/l/…").wait_for(timeout=5000)


def test_starter(isolated, tmp_path):
    import json

    f = tmp_path / "starter.json"
    f.write_text(
        json.dumps(
            [
                dict(
                    day="2026-12-24",
                    title="12月24日（2） ",
                    rows=[header, row("Example", 200)],
                )
            ]
        )
    )
    sync.seed(f)
    assert api.status()["sheets"] == 0 and api.listing()["total"] == 1
    sync.save("12月24日（2） ", "2026-12-24", [header, row("Example", 900)])
    sync.seed(f)
    assert api.listing()["items"][0]["n"] == 900


def test_month(isolated):
    selected = sync.schedule(
        ["1月3日", "1月2日", "12月4日（2） ", "12月3日", "11月15日"],
        True,
        date(2027, 1, 2),
    )
    assert selected == [("1月2日", "2027-01-02"), ("12月4日（2） ", "2026-12-04")]
    assert (
        len(h.parse([header, row("Example", 600), ["国内新游"], row("Ignored", 300)]))
        == 1
    )
    assert (
        h.package("https://apkcombo.com/zh/apk-downloader/#package=org.example.demo")
        == "org.example.demo"
    )


def test_filter_and_report_447(isolated,monkeypatch):
    monkeypatch.setattr(sync,"status",dict(message="同步完成",completed=1,total=1,failed=[]))
    with h.db() as c:
        c.execute("INSERT INTO games(id,k,name) VALUES(1,'legacy','A玩家移植版')")
        c.execute("INSERT INTO alerts(id,kind,detail) VALUES(1,'test','test')")
        c.execute("INSERT INTO versions(id,source) VALUES(1,'test')")
        c.execute("INSERT INTO entries(title,k,name) VALUES('x','legacy','A玩家移植版')")
    h.init()
    with h.db() as c:
        for t in ("games","alerts","versions","entries"):
            assert not c.execute("SELECT 1 FROM "+t).fetchone()
    before=sync.begin_sync()
    rows=[header,row("测试玩家 移植",9999999),row("A網頁版",9999999,"预约"),row("B网页版",8888888),
          row("保留手机版",500),row("同包名别名",300)]
    sync.save("x","2026-12-29",rows)
    assert len(sync.begin_sync())==1
    assert sync.finish_sync(before,True)["names"]==["保留手机版"]
    before=sync.begin_sync()
    sync.save("x","2026-12-29",rows)
    assert sync.finish_sync(before,False)["names"]==[]
    sync.save("y","2026-12-29",rows[:4])
    h.init()
    assert api.status()["report"]["names"]==[]


def test_book_history_by_name(isolated,tmp_path,monkeypatch):
    from openpyxl import Workbook
    w=Workbook()
    w.active.title="2020-01-01"
    w.active.append(header)
    w.active.append(row("Old",500,pkg="org.demo.Old"))
    for title in ("2020-02-20","2020-02-20 (2)"):
        sheet=w.create_sheet(title)
        sheet.append(header)
        sheet.append(row("Latest",600))
    path=tmp_path/"input.xlsx"
    def read(name):
        w.save(path)
        monkeypatch.setattr(sync,"status",dict(completed=0,failed=[]))
        sync.local(True,path,name,"all")
        return sync.status["completed"]
    assert read("A.xlsx")==3
    w.active.append(row("Ignored",200))
    sheet.append(row("Revision",500))
    assert read("a.XLSX")==2
    with h.db() as c:
        names={r[0] for r in c.execute("SELECT name FROM entries")}
    assert names=={"Old","Latest","Revision"}
    assert read("B.xlsx")==3
    invalid=w.create_sheet("2020-02-21")
    assert read("C.xlsx")==4 and sync.status["failed"]
    invalid.append(header)
    invalid.append(row("More",400))
    assert read("C.xlsx")==4 and not sync.status["failed"]
    assert read("C.xlsx")==1


def test_reservation_markers():
    records=h.parse([header,row("A",200,"預約"),row("B",300,"pre-registration"),
                     row("C",400,"预约结束，已上架")])
    assert [records[k][1] for k in ("a","b","c")]==[1,1,0]


@pytest.mark.skipif(not os.getenv("TEST_CHROMIUM"),reason="Chromium required")
def test_daily_cached_art_and_pending_labels():
    from pathlib import Path
    from urllib.parse import urlsplit
    from playwright.sync_api import sync_playwright
    dist=Path("frontend/dist")
    if not (dist/"index.html").exists():pytest.skip("build frontend")
    daily={}
    for i,source in enumerate(("apkpure","apkpure_intl","apkcombo_new","apkcombo","apkcombo_trending","apkvision_updated","apkvision_new")):
        daily[source]=[dict(vision_no_pkg=i==6,id=i+1,app_name="Demo"+str(i),package_name="" if i>=5 else "com.Demo.game"+str(i),
            icon_url="https://apkvision.org/demo.png" if i>=5 else "",detail_url="https://apkvision.org/game/"+str(i))]
    def handle(route):
        path=urlsplit(route.request.url).path
        if path=="/":return route.fulfill(path=dist/"index.html",content_type="text/html")
        if path.startswith("/assets/"):
            return route.fulfill(path=dist/path[1:],content_type="text/javascript" if path.endswith(".js") else "text/css")
        if path=="/api/icon-cache/batch":
            import base64
            svg=b'<svg xmlns="http://www.w3.org/2000/svg" width="48" height="48"/>'
            return route.fulfill(json={k:"data:image/svg+xml;base64,"+base64.b64encode(svg).decode() for k in route.request.post_data_json if k.startswith("com.")})
        if path=="/api/icon-cache/status":
            return route.fulfill(json=[dict(id=i+1,source=src,key=str(i),reason="",fillable=False) for i,src in enumerate(daily)])
        if path.startswith("/api/artwork/"):
            return route.fulfill(content_type="image/svg+xml",body='<svg xmlns="http://www.w3.org/2000/svg" width="48" height="48"><rect width="48" height="48" fill="green"/></svg>')
        return route.fulfill(json={"/api/ready":{"status":"ready"},"/api/daily-updates":daily}.get(path,{}))
    with sync_playwright() as pw:
        with pw.chromium.launch(executable_path=os.environ["TEST_CHROMIUM"]) as b:
            page=b.new_page(viewport=dict(width=1560,height=1100))
            page.route("**/*",handle)
            page.goto("http://127.0.0.1:8000/")
            for i in range(7):
                page.locator(".catalog nav button").nth(i+2).click()
                page.wait_for_function("i=>document.querySelector('.game .name')?.textContent==='Demo'+i && document.querySelector('.game img')?.naturalWidth===48",arg=i,timeout=6000)
                if i<5:assert page.locator(".game img").first.get_attribute("src").startswith("data:image/")
                if i>=5:assert page.locator(".game .pkg").first.evaluate("el=>parseFloat(getComputedStyle(el).fontSize)")>=16
                assert (page.locator(".game .pkg").first.inner_text()=="玩家移植（port）")== (i==6)

            page.get_by_text("图标统计与补全",exact=True).first.click()
            page.wait_for_function("Array.from(document.querySelectorAll('.el-dialog')).some(d=>d.innerText.includes('100.0% (1/1)'))",timeout=6000)


def test_identity452(isolated):
    sync.save("old","2026-01-01",[header,row("绝地求生",800,pkg="com.PUBG.Game")])
    sync.save("new","2026-01-02",[header,row("绝地求生4.7",200,pkg="")])
    with h.db() as c:
        assert [tuple(r) for r in c.execute("SELECT pkg,n FROM games")]==[("com.PUBG.Game",200)]
    sync.save("next","2026-01-03",[header+["包名"],row("别名",130,pkg="")+["com.PUBG.Game"]])
    sync.save("later","2026-01-04",[header,row("绝地求生2",666,pkg=""),
        row("同名",301,pkg="com.region.A"),row("同名",302,pkg="com.region.B")])
    with h.db() as c:
        assert dict(c.execute("SELECT pkg,n FROM games"))=={"com.PUBG.Game":130,"":666,"com.region.A":301,"com.region.B":302}
    sync.save("missing","2026-01-05",[header,row("同名",400,pkg=""),row("绝地求生 v4.8","",pkg="")])
    with h.db() as c:
        assert c.execute("SELECT n FROM games WHERE pkg='com.PUBG.Game'").fetchone()[0] is None
        assert c.execute("SELECT count(*) FROM games WHERE pkg=''").fetchone()[0]==2


def test_reserve_exclusions_452(isolated):
    sync.save("old","2026-01-01",[header,row("绝地求生","","预约","com.Game.Pubg")])
    sync.save("new","2026-01-02",[header,row("绝地求生4.7",120,"预约",""),
        row("重复",100,"预约","com.Game.Pubg"),row("忽略",5000,"新版预约","com.ignore.game"),
        row("忽略2（新版本预约）",3000,"预约","com.ignore.game2")])
    with h.db() as c:
        assert [tuple(r) for r in c.execute("SELECT pkg,n,res FROM games")]==[("com.Game.Pubg",120,1)]


def test_vision_evidence():
    from bs4 import BeautifulSoup
    from backend.core.catalog import vision_package,vision_checked_empty
    soup=lambda h:BeautifulSoup(h,"html.parser")
    assert not vision_checked_empty(soup("<h1>Not available</h1>"))
    assert vision_checked_empty(soup('<h1>Sample</h1><div class="apk-version-number">1.0</div>'))
    page=soup("<h1>Sample</h1><table><tr><td>Package name</td><td>com.Demo.Racing</td></tr></table>")
    assert vision_package(page)=="com.Demo.Racing" and not vision_checked_empty(page)
