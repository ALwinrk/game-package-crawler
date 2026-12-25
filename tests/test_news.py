import asyncio
from datetime import datetime
import pytest
from backend import news, hot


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
        news.parse(
            "GameKee", '<a class="news-item" href="/12.html">《闪电指令》开放预约</a>'
        )[1][0][0]
        == "闪电指令"
    )


def test_save(db):
    now = datetime.now()

    def save(rows, site="GameKee"):
        return news.save({site: ("HTTP", 10, rows, "")}, now, "test")

    item = ("A", "预约", "a", "https://example.com")
    assert not save([item])
    assert not save([], "Gematsu")
    assert news.done("test")
    assert not save([item], "Gematsu")
    assert save([("A", "上线报道", "b", "url")]) == ["预约转上线报道 · A"]
    with hot.db() as c:
        c.execute(
            "INSERT INTO games(k,name,res,pkg) VALUES('wingit','Wing It',1,'com.test.game')"
        )
    new = [("Wing It", "上线报道", "c", "url"), ("B", "首次公开", "d", "url")]
    assert save(new) == ["预约转上线报道 · Wing It", "发现新游 · B"]
    assert not save(new)
    assert news.listing()["events"][1]["pkg"] == "com.test.game"
    assert len(news.listing()["events"]) == 4


@pytest.mark.asyncio
async def test_concurrent(db, monkeypatch):
    async def collect():
        await asyncio.sleep(0.03)
        return {}

    monkeypatch.setattr(news, "collect", collect)
    assert await asyncio.gather(news.run(), news.run()) == [True, False]


@pytest.mark.asyncio
async def test_fallback(monkeypatch):
    async def direct(client, site):
        return (0 if site == "GameKee" else 10, [])

    def render(sites):
        assert list(sites) == ["GameKee"]
        return {"GameKee": "TimeoutError"}

    monkeypatch.setattr(news, "direct", direct)
    monkeypatch.setattr(news, "render", render)
    result = await news.collect()
    assert len(result) == 5 and "TimeoutError" in result["GameKee"][3]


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
