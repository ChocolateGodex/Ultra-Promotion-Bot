import asyncio
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from cryptography.fernet import Fernet
from telethon.errors import FloodWaitError
from accounts import normalize_link
from main import Bot, is_admin
from scheduler import Scheduler, make_pairs
from store import Store


class FakeManager:
    def __init__(self, flood=False): self.calls=[]; self.flood=flood
    async def send(self, uid, link, message):
        self.calls.append((uid,link,message))
        if self.flood: raise FloodWaitError(request=None,capture=10)
    async def join(self, uid, link): self.calls.append((uid,link,'join'))


class CoreTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.key=Fernet.generate_key().decode()
        self.st=Store(Path(self.tmp.name)/'test.sqlite3',self.key)
        for i in range(1,4): self.st.put_account(i,f'Account {i}',f'secret-{i}')
        self.st.add_group('@first_group'); self.st.add_group('@second_group')
        self.st.set('message','Promotion'); self.st.set('interval','0'); self.st.set('join_interval','0')
        self.notices=[]
        async def notify(message): self.notices.append(message)
        self.mgr=FakeManager(); self.s=Scheduler(self.st,self.mgr,notify)

    def tearDown(self): self.st.db.close(); self.tmp.cleanup()

    def test_encryption_and_selection(self):
        raw=self.st.db.execute('SELECT secret FROM accounts WHERE id=1').fetchone()[0]
        self.assertNotIn(b'secret-1',raw)
        self.assertEqual(self.st.account(1)['session'],'secret-1')
        self.st.toggle_account(2)
        self.assertEqual([x['id'] for x in self.st.accounts(True)],[1,3])
        self.st.toggle_group(1)
        self.assertEqual([x['id'] for x in self.st.groups(True)],[2])

    def test_limit_and_links(self):
        self.assertEqual(normalize_link('https://t.me/ExampleGroup/'),'@examplegroup')
        self.assertEqual(normalize_link('t.me/joinchat/ABC_123'),'https://t.me/+ABC_123')
        for s in ['https://evil.example/foo','https://t.me/a/b','../../evil','@x']:
            with self.assertRaises(ValueError): normalize_link(s)
        for i in range(4,101): self.st.put_account(i,str(i),'secret')
        with self.assertRaises(ValueError): self.st.put_account(101,'extra','secret')
        self.st.put_account(100,'replacement','new-secret')

    async def test_campaign_rotates_accounts_then_moves_group(self):
        pairs=make_pairs(self.st.accounts(True),self.st.groups(True))
        self.assertEqual(pairs,[[1,1],[2,1],[3,1],[1,2],[2,2],[3,2]])
        self.st.new_job('campaign',pairs,time.time()+60,time.time())
        await self.s.run('campaign')
        self.assertEqual([c[0] for c in self.mgr.calls],[1,2,3,1,2,3])
        self.assertEqual(self.st.job('campaign')['status'],'completed')
        self.assertEqual(self.st.job('campaign')['sent'],6)

    async def test_expiration_before_first_send(self):
        self.st.new_job('campaign',[[1,1]],time.time()-1,time.time())
        await self.s.run('campaign')
        self.assertEqual(self.st.job('campaign')['status'],'expired')
        self.assertEqual(self.mgr.calls,[])

    async def test_flood_wait_stops_and_persists_global_cooldown(self):
        self.s.manager=FakeManager(flood=True)
        self.st.new_job('campaign',[[1,1],[2,1]],time.time()+60,time.time())
        await self.s.run('campaign')
        job=self.st.job('campaign')
        self.assertEqual(job['status'],'flood_wait'); self.assertEqual(job['position'],1)
        self.assertEqual(job['failed'],1); self.assertGreater(float(self.st.get('flood_until')),time.time())
        bot=Bot(self.st,self.mgr,42)
        with self.assertRaises(ValueError): bot.can_run('join')

    async def test_join_job_and_permissions(self):
        self.st.new_job('join',[[1,1],[2,1]],0,time.time())
        await self.s.run('join')
        self.assertEqual(self.mgr.calls,[(1,'@first_group','join'),(2,'@first_group','join')])
        self.assertEqual(self.st.job('join')['status'],'completed')
        self.assertTrue(is_admin(SimpleNamespace(effective_user=SimpleNamespace(id=42),effective_chat=SimpleNamespace(type='private')),42))
        self.assertFalse(is_admin(SimpleNamespace(effective_user=SimpleNamespace(id=43),effective_chat=SimpleNamespace(type='private')),42))
        self.assertFalse(is_admin(SimpleNamespace(effective_user=SimpleNamespace(id=42),effective_chat=SimpleNamespace(type='group')),42))

    async def test_stop_cancels_wait_and_preserves_queue(self):
        self.st.new_job('campaign',[[1,1],[2,1]],time.time()+60,time.time()+30)
        await self.s.start('campaign'); await asyncio.sleep(0)
        await self.s.stop('campaign')
        self.assertEqual(self.st.job('campaign')['status'],'stopped')
        self.assertEqual(self.st.job('campaign')['position'],0)
        self.assertEqual(self.mgr.calls,[])

    async def test_groups_batch_validation_is_atomic(self):
        b=Bot(self.st,self.mgr,42); m=SimpleNamespace(reply_text=AsyncMock())
        before=len(self.st.groups())
        with self.assertRaises(ValueError): await b.add_groups(m,'@good_group\nhttps://bad.example/')
        self.assertEqual(len(self.st.groups()),before)

    def test_application_construction(self):
        from telegram.ext import Application, CommandHandler, filters
        app=Application.builder().token('123456:fake').build()
        bot=Bot(self.st,self.mgr,42)
        app.add_handler(CommandHandler('start',bot.start,filters=filters.ChatType.PRIVATE))

if __name__=='__main__': unittest.main()
