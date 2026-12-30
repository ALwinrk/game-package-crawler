from datetime import datetime
import pytest
from backend import hot,hot_api
from backend.cron import fixed

def test_slots(tmp_path,monkeypatch):
    monkeypatch.setattr(hot,'DB',tmp_path/'schedule.db')
    slots=[]
    for m in range(1440):
        now=datetime(2026,12,28,m//60,m%60,tzinfo=fixed.ZONE)
        if fixed.claim('hot',now):
            slots.append(now.strftime('%H:%M'))
            assert not fixed.claim('hot',now)
            assert fixed.claim('lists',now)
    assert slots==['10:10','11:10','14:00','16:00','17:30']
    assert datetime.fromtimestamp(fixed.next_time(now),fixed.ZONE).strftime('%d %H:%M')=='29 10:10'

@pytest.mark.asyncio
async def test_pause_and_block(tmp_path,monkeypatch):
    monkeypatch.setattr(hot,'DB',tmp_path/'hot.db')
    monkeypatch.setattr(hot_api,'last_start',0)
    monkeypatch.setattr(hot_api.get_settings(),'hot_auto',False)
    monkeypatch.setattr(hot_api,'match_local',lambda:None)
    hot.init()
    hot_api.queue.init()
    with hot.db() as c:
        c.execute("INSERT INTO games(k,name,pkg,res,low) VALUES('demo','Demo','demo.test',1,0)")
    monkeypatch.setattr(hot_api,'recent',lambda rows:[])
    async def blocked(rows):raise PermissionError
    monkeypatch.setattr(hot_api,'scan',blocked)
    assert '0 个' in await hot_api.batch()
    hot_api.last_start=0
    assert '受限' in await hot_api.batch(True)
    hot_api.last_start=0
    assert '冷却中' in await hot_api.batch(True)


def test_queue_restart_and_filters(tmp_path,monkeypatch):
    from backend import hot_queue as q
    monkeypatch.setattr(hot,'DB',tmp_path/'queue.db')
    hot.init()
    q.init()
    with hot.db() as c:
        c.executemany("INSERT INTO games(k,name,pkg,res,low,paused,launched) VALUES(?,?,?,?,?,?,?)",
            [(str(i),str(i),f"com.g{i}",int(i==6),0,0,"") for i in range(30)]+
            [("alias","alias","COM.G0",0,0,0,""),("x","x","com.x",0,0,1,""),
             ("unknown","unknown","",0,0,0,""),("old","old","com.old",1,0,0,"yes")])
    assert not q.prepare("all")
    assert q.status()["total"]==30
    assert q.next_item()[0]=="com.g6"
    q.skip("com.g6")
    q.init()
    assert q.status()["state"]=="interrupted"
    assert not q.prepare("resume")
    assert q.status()["remaining"]==29 and q.next_item()[0]!="com.g6"
    q.state("stopped","")
    assert not q.prepare("page",[1,2,31])
    assert q.status()["total"]==2
    assert q.permission(True,30)==0 and q.permission(True,30)>0


@pytest.mark.asyncio
async def test_full_and_single_449(tmp_path,monkeypatch):
    from backend import hot_queue as q
    import asyncio
    monkeypatch.setattr(hot,'DB',tmp_path/'queue.db')
    hot.init()
    q.init()
    with hot.db() as c:
        c.executemany("INSERT INTO games(k,name,pkg,res,low) VALUES(?,?,?,0,0)",
                      [(str(i),str(i),f"app.g{i}") for i in range(123)])
    monkeypatch.setattr(hot_api.get_settings(),"hot_auto",True)
    monkeypatch.setattr(hot_api,"match_local",lambda:None)
    monkeypatch.setattr(hot_api,"recent",lambda rows:[("local","1.2","")])
    def record(rows,infos,states,pkg,source):
        with hot.db() as c:q.mark(c,pkg,source)
    monkeypatch.setattr(hot_api,"record",record)
    with hot.db() as c:
        c.execute("UPDATE games SET checked=unixepoch(),due=unixepoch()+86400")
        c.execute("UPDATE hot_requests SET day=?,n=100,last=0",(q.today(),))
    assert q.permission(True,30)==0
    for left in (0,0):
        await hot_api.batch()
        assert q.status()["remaining"]==left
    assert q.status()["state"]=="done" and q.status()["cached"]==123
    checked=[]
    event=asyncio.Event()
    async def mock_scan(rows):
        checked.append(rows[0]["pkg"])
        await event.wait()
        return [],{}
    monkeypatch.setattr(hot_api,"recent",lambda rows:[])
    monkeypatch.setattr(hot_api,"scan",mock_scan)
    monkeypatch.setattr(q,"permission",lambda *args:0)
    assert await hot_api.start("all")=="任务已启动"
    await hot_api.job("pause",[])
    event.set()
    await hot_api._task
    assert q.status()["state"]=="paused"
    assert await hot_api.start("single",[3])=="单款排查完成，原队列已保留"
    assert checked==["app.g2"] and q.status()["remaining"]==122
    await hot_api.start("resume")
    await hot_api._task
    assert q.status()["remaining"]==0
    assert len(checked)==len(set(checked))==123
    checked.clear()
    result=await hot_api.job("single",[4])
    assert result["message"]=="任务已启动"
    await hot_api._task
    assert checked==["app.g3"] and q.status()["total"]==1


def test_reservation_schedule(tmp_path,monkeypatch):
    from backend import hot_queue as q
    monkeypatch.setattr(hot,'DB',tmp_path/'schedule.db')
    hot.init()
    q.init()
    slots=[]
    for m in range(1440):
        now=datetime(2026,12,28,m//60,m%60,tzinfo=fixed.ZONE)
        if fixed.claim("reserve",now):
            slots.append(now.strftime("%H:%M"))
            assert not fixed.claim("reserve",now)
    assert slots==["10:00","14:00","17:00"]
    with hot.db() as c:
        c.executemany("INSERT INTO games(k,name,pkg,res,low) VALUES(?,?,?,?,0)",
                      [('a','A','com.Res',1),('b','B','com.Live',0),('c','C','com.RES',1)])
    assert not q.prepare("auto",audience=1)
    assert q.status()["total"]==1 and q.next_item()[0]=="com.res"
    assert not q.prepare("auto",audience=2,append=True)
    assert q.status()["total"]==2
    q.skip("com.res")
    assert q.next_item()[0]=="com.live"
    q.state("done","")
    assert not q.prepare("auto",audience=2)
    assert q.status()["total"]==1 and q.next_item()[0]=="com.live"
    q.state("done","")
    assert not q.prepare("auto",audience=3)
    assert q.status()["total"]==2
