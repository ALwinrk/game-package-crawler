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
    monkeypatch.setattr(hot_api,'next_jobs',lambda m:[dict(pkg='demo.test')])
    async def blocked(rows):raise PermissionError
    monkeypatch.setattr(hot_api,'scan',blocked)
    assert '0 个' in await hot_api.batch()
    hot_api.last_start=0
    assert '受限' in await hot_api.batch(True)
    hot_api.last_start=0
    assert '冷却中' in await hot_api.batch(True)
