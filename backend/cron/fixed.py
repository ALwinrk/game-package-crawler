"""Fixed Beijing windows. Persist claims before network work; never catch up."""
from datetime import datetime,timezone,timedelta
from backend import hot

ZONE=timezone(timedelta(hours=8))
RESERVE_TIMES=("10:00","14:00","17:00")
TIMES=("10:10","11:10","14:00","16:00","17:30")

def next_time(now):
    for label in TIMES:
        h,m=map(int,label.split(':'))
        due=now.replace(hour=h,minute=m,second=0,microsecond=0)
        if due>now:return int(due.timestamp())
    return next_time((now+timedelta(days=1)).replace(hour=0,minute=0))

def claim(group,now):
    if now.strftime('%H:%M') not in (RESERVE_TIMES if group=="reserve" else TIMES):return False
    with hot.db() as c:
        c.execute('CREATE TABLE IF NOT EXISTS fixed_runs(kind TEXT PRIMARY KEY,slot TEXT)')
        return bool(c.execute("""INSERT INTO fixed_runs VALUES (?,?)
            ON CONFLICT(kind) DO UPDATE SET slot=excluded.slot WHERE slot<excluded.slot""",
            (group,now.strftime('%Y%m%d%H%M'))).rowcount)
