"""Telegram user account sessions and approved-group operations."""
import re
import time
from telethon import TelegramClient, events, errors, functions, types
from telethon.sessions import StringSession

LINK = re.compile(r'^(?:@[A-Za-z][A-Za-z0-9_]{3,31}|https?://t\.me/(?:\+[A-Za-z0-9_-]+|joinchat/[A-Za-z0-9_-]+|[A-Za-z][A-Za-z0-9_]{3,31}))$')


def normalize_link(value):
    value=value.strip().rstrip('/')
    if value.startswith('t.me/'): value='https://'+value
    if value.startswith('http://t.me/'): value='https://'+value[len('http://'):]
    if not LINK.fullmatch(value): raise ValueError('Invalid group link: '+value[:100])
    inv = invite_hash(value)
    if inv: return 'https://t.me/+' + inv
    return '@' + username(value).lower()


def invite_hash(link):
    if 't.me/+' in link: return link.split('t.me/+',1)[1]
    if 't.me/joinchat/' in link: return link.split('t.me/joinchat/',1)[1]
    return None


def username(link):
    return link[1:] if link.startswith('@') else link.rsplit('/',1)[-1]


class AccountManager:
    def __init__(self, store, api_id, api_hash):
        self.store=store; self.api_id=api_id; self.api_hash=api_hash; self.clients={}

    def fresh(self, session=''):
        # flood_sleep_threshold=0 ensures we handle FloodWait rather than silently sleeping.
        return TelegramClient(StringSession(session), self.api_id, self.api_hash, flood_sleep_threshold=0, request_retries=0)

    async def attach(self, client):
        me=await client.get_me()
        if not me or getattr(me,'bot',False): raise ValueError('This is not an authorized user account session.')
        uid=me.id
        name=' '.join(x for x in [getattr(me,'first_name',''),getattr(me,'last_name','')] if x) or str(uid)
        encoded=StringSession.save(client.session)
        self.store.put_account(uid,name,encoded)
        old=self.clients.get(uid)
        if old and old is not client: await old.disconnect()
        self.clients[uid]=client
        self.register_welcome(client,uid)
        return uid,name

    def register_welcome(self, client, uid):
        @client.on(events.NewMessage(incoming=True))
        async def on_dm(event):
            if not event.is_private or not self.store.get('welcome_enabled')=='1': return
            text=self.store.get('welcome').strip()
            if not text: return
            sender=await event.get_sender()
            if not sender or getattr(sender,'bot',False) or getattr(sender,'id',None)==uid: return
            now=time.time()
            if not self.store.reply_due(uid,sender.id,now): return
            # Mark before sending to avoid duplicate replies when several updates arrive.
            self.store.mark_reply(uid,sender.id,now)
            try: await event.reply(text, link_preview=False)
            except Exception: pass  # Do not log private message contents or retry in a loop.

    async def get(self, uid):
        existing=self.clients.get(uid)
        if existing and existing.is_connected(): return existing
        if existing:
            try: await existing.disconnect()
            except Exception: pass
            self.clients.pop(uid,None)
        row=self.store.account(uid)
        if not row: raise ValueError('Account no longer exists.')
        client=self.fresh(row['session']); await client.connect()
        if not await client.is_user_authorized():
            await client.disconnect(); raise ValueError('Session expired. Re-add the account.')
        self.clients[uid]=client; self.register_welcome(client,uid)
        return client

    async def restore(self):
        failed=0
        for row in self.store.accounts():
            try: await self.get(row['id'])
            except Exception: failed+=1
        return failed

    async def remove(self, uid):
        client=self.clients.pop(uid,None)
        if client: await client.disconnect()
        self.store.remove_account(uid)

    async def close(self):
        for client in list(self.clients.values()):
            try: await client.disconnect()
            except Exception: pass
        self.clients.clear()

    async def join(self, uid, link):
        c=await self.get(uid); inv=invite_hash(link)
        if inv:
            info = await c(functions.messages.CheckChatInviteRequest(inv))
            if isinstance(info, types.ChatInviteAlready): return 'Already joined'
            if getattr(info, 'broadcast', False) or (getattr(info, 'channel', False) and not getattr(info, 'megagroup', False)):
                raise ValueError('Target is not a group.')
            try: await c(functions.messages.ImportChatInviteRequest(inv))
            except errors.UserAlreadyParticipantError: return 'Already joined'
            except errors.InviteRequestSentError: raise ValueError('Join request pending group admin approval')
        else:
            entity = await c.get_entity(username(link))
            if not (isinstance(entity, types.Chat) or (isinstance(entity, types.Channel) and getattr(entity, 'megagroup', False))):
                raise ValueError('Target is not a group.')
            try: await c(functions.channels.JoinChannelRequest(entity))
            except errors.UserAlreadyParticipantError: return 'Already joined'
        return 'Joined'

    async def send(self, uid, link, message):
        c=await self.get(uid); inv=invite_hash(link)
        if inv:
            result=await c(functions.messages.CheckChatInviteRequest(inv))
            if not isinstance(result, types.ChatInviteAlready):
                raise ValueError('Account is not a member of this invite group.')
            entity=result.chat
        else:
            entity=await c.get_entity(username(link))
        if not (isinstance(entity, types.Chat) or (isinstance(entity, types.Channel) and getattr(entity,'megagroup',False))):
            raise ValueError('Target is not a group.')
        await c.send_message(entity, message, link_preview=False)
