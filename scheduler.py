"""Single-instance persistent sequential job scheduler."""
import asyncio
import time
from telethon.errors import FloodWaitError


def make_pairs(accounts, groups):
    # All accounts take turns for one group before the next group.
    return [[a['id'],g['id']] for g in groups for a in accounts]


class Scheduler:
    def __init__(self, store, manager, notify):
        self.store=store; self.manager=manager; self.notify=notify; self.tasks={}

    async def start(self, kind):
        task=self.tasks.get(kind)
        if task and not task.done(): return
        self.tasks[kind]=asyncio.create_task(self.run(kind), name='upb-'+kind)

    async def stop(self, kind):
        job=self.store.job(kind)
        if job and job['status']=='running': self.store.update_job(kind,status='stopped')
        task=self.tasks.pop(kind,None)
        if task and not task.done():
            task.cancel()
            try: await task
            except asyncio.CancelledError: pass

    async def close(self):
        # Preserve running status so a single restarted instance resumes its queue.
        for task in self.tasks.values(): task.cancel()
        await asyncio.gather(*self.tasks.values(),return_exceptions=True)
        self.tasks.clear()

    async def run(self, kind):
        try:
            await self._run(kind)
        except asyncio.CancelledError: raise
        except Exception:
            job=self.store.job(kind)
            if job and job['status']=='running': self.store.update_job(kind,status='error')
            await self.notify(f'{kind.title()} stopped because of an internal error. Check the service logs.')

    async def _run(self, kind):
        while True:
            job=self.store.job(kind)
            if not job or job['status']!='running': return
            now=time.time()
            if float(self.store.get('flood_until') or 0)>now:
                self.store.update_job(kind,status='flood_wait')
                await self.notify(f'⏸ {kind.title()} paused for a Telegram cooldown.')
                return
            if kind=='campaign' and now>=job['ends_at']:
                self.store.update_job(kind,status='expired')
                await self.notify(f'⏰ Campaign duration ended. Sent: {job["sent"]}; failed/skipped: {job["failed"]}.')
                return
            if job['position']>=len(job['items']):
                self.store.update_job(kind,status='completed')
                await self.notify(f'✅ {kind.title()} queue finished. Successful: {job["sent"]}; failed/skipped: {job["failed"]}.')
                return
            delay=max(0,job['next_at']-now)
            if delay:
                if kind=='campaign': delay=min(delay,max(0,job['ends_at']-now))
                await asyncio.sleep(delay); continue
            uid,gid=job['items'][job['position']]
            group=self.store.group(gid)
            interval=int(self.store.get('interval' if kind=='campaign' else 'join_interval'))
            # Claim before attempting: after an abrupt restart a send may be skipped, never replayed.
            self.store.update_job(kind,position=job['position']+1,next_at=now+interval)
            try:
                if not group: raise ValueError('Group was removed.')
                if kind=='campaign': await self.manager.send(uid,group['link'],self.store.get('message'))
                else: await self.manager.join(uid,group['link'])
                self.store.update_job(kind,sent=job['sent']+1,next_at=time.time()+interval)
            except FloodWaitError as e:
                # Do not evade Telegram limits by switching accounts: pause the whole job.
                current=self.store.job(kind)
                self.store.set('flood_until',str(time.time()+int(e.seconds)))
                self.store.update_job(kind,failed=current['failed']+1,status='flood_wait')
                await self.notify(f'⏸ {kind.title()} paused: Telegram requested a wait of {e.seconds} seconds. The attempted item was skipped. Wait at least that long before starting a new job.')
                return
            except Exception as e:
                current=self.store.job(kind)
                self.store.update_job(kind,failed=current['failed']+1,next_at=time.time()+interval)
                # Only exception type, never private messages, sessions, or API credentials.
                await self.notify(f'⚠️ {kind.title()} item skipped (account {uid}, group #{gid}): {type(e).__name__}.')
