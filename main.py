"""Ultra Promotion Bot — one-admin Telegram campaign controller."""
import asyncio
import logging
import os
import re
import tempfile
import time
from pathlib import Path

from cryptography.fernet import Fernet
from telethon import errors, TelegramClient
from telethon.sessions import StringSession
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, MessageHandler, filters

from accounts import AccountManager, normalize_link
from scheduler import Scheduler, make_pairs
from store import Store

logging.basicConfig(level=logging.WARNING, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
logging.getLogger('httpx').setLevel(logging.WARNING)
log=logging.getLogger('ultra-promotion')

def env():
    token=os.getenv('BOT_TOKEN','').strip(); api_hash=os.getenv('API_HASH','').strip(); key=os.getenv('SESSION_ENCRYPTION_KEY','').strip()
    try: admin=int(os.getenv('ADMIN_ID','0')); api_id=int(os.getenv('API_ID','0')); Fernet(key.encode())
    except Exception: raise SystemExit('Set a valid ADMIN_ID, API_ID and SESSION_ENCRYPTION_KEY in the environment.')
    if not token or admin <= 0 or api_id <= 0 or not api_hash: raise SystemExit('Set BOT_TOKEN, ADMIN_ID, API_ID and API_HASH in the environment.')
    return token,admin,api_id,api_hash,key


def kb(rows): return InlineKeyboardMarkup([[InlineKeyboardButton(t,callback_data=d) for t,d in row] for row in rows])
def back(): return [('🏠 Home','home')]


def home_keyboard():
    return kb([[('👤 Accounts','accounts:0'),('👥 Groups','groups:0')],
               [('📣 Campaign','campaign'),('🔗 Join groups','join')],
               [('💬 Welcome reply','welcome'),('ℹ️ Help','help')]])


def is_admin(update, admin):
    return bool(update.effective_user and update.effective_user.id==admin and update.effective_chat and update.effective_chat.type=='private')


def pages(rows, prefix, page, size=8):
    start=page*size; current=rows[start:start+size]; nav=[]
    if page>0: nav.append(('⬅️',f'{prefix}:{page-1}'))
    if start+size<len(rows): nav.append(('➡️',f'{prefix}:{page+1}'))
    return current, nav


class Bot:
    def __init__(self, store, manager, admin):
        self.store=store; self.manager=manager; self.admin=admin; self.scheduler=None; self.app=None
        self.state=None; self.login_client=None; self.phone=None; self.phone_hash=None

    async def notify(self, message):
        try: await self.app.bot.send_message(chat_id=self.admin,text=message)
        except Exception: log.warning('Could not notify admin')

    async def setup(self, app):
        self.app=app; self.scheduler=Scheduler(self.store,self.manager,self.notify)
        failed=await self.manager.restore()
        for kind in ('join','campaign'):
            job=self.store.job(kind)
            if job and job['status']=='running': await self.scheduler.start(kind)
        if failed: await self.notify(f'{failed} account(s) could not reconnect; re-add them if their sessions expired.')

    async def shutdown(self, app):
        if self.scheduler: await self.scheduler.close()
        if self.login_client: await self.login_client.disconnect()
        await self.manager.close()

    async def clear_state(self):
        if self.login_client:
            try: await self.login_client.disconnect()
            except Exception: pass
        self.login_client=None; self.phone=None; self.phone_hash=None; self.state=None

    async def start(self, update, context):
        if not is_admin(update,self.admin): return
        await self.clear_state()
        await update.message.reply_text('🚀 ULTRA PROMOTION BOT\n\nOne admin. Your accounts. Your approved groups.\nChoose an action:',reply_markup=home_keyboard())

    async def prompt(self, message, state, text):
        await self.clear_state(); self.state=state
        await message.reply_text(text,reply_markup=kb([[('✖️ Cancel','cancel')]]))

    async def accounts_menu(self, message, page=0):
        rows=self.store.accounts(); current,nav=pages(rows,'accounts',page)
        buttons=[]
        for a in current:
            label=('✅ ' if a['selected'] else '▫️ ')+a['name'][:20]
            buttons.append([(label,f'atoggle:{a["id"]}:{page}'),('🗑',f'aremove:{a["id"]}:{page}')])
        if nav: buttons.append(nav)
        buttons += [[('➕ Login by phone','login'),('🔑 Import session','import')],back()]
        await message.reply_text(f'👤 Accounts: {len(rows)}/100\nTap a name to select or unselect it. 🗑 removes its saved session (does not log it out on Telegram).',reply_markup=kb(buttons))

    async def groups_menu(self, message, page=0):
        rows=self.store.groups(); current,nav=pages(rows,'groups',page)
        buttons=[]
        for g in current:
            buttons.append([(('✅ ' if g['selected'] else '▫️ ')+g['link'][:24],f'gtoggle:{g["id"]}:{page}'),('🗑',f'gremove:{g["id"]}:{page}')])
        if nav: buttons.append(nav)
        buttons += [[('➕ Add approved groups','gadd')],back()]
        await message.reply_text(f'👥 Approved groups: {len(rows)}/50\nTap a link to select or unselect it. Only add groups whose admins allow your promotions.',reply_markup=kb(buttons))

    def job_text(self,kind):
        j=self.store.job(kind)
        return f'{j["status"]} • {j["position"]}/{len(j["items"])} attempted • {j["sent"]} successful • {j["failed"]} failed/skipped' if j else 'not started'

    async def campaign_menu(self, message):
        a=len(self.store.accounts(True)); g=len(self.store.groups(True)); interval=int(self.store.get('interval'))//60; duration=int(self.store.get('duration'))//60
        text=self.store.get('message')
        preview=(text[:220]+'…') if len(text)>220 else (text or '(not set)')
        await message.reply_text(f'📣 CAMPAIGN\nAccounts: {a} selected\nGroups: {g} selected\nQueue: up to {a*g} sends\nInterval: {interval} minutes between attempts\nDuration: {duration} minutes\nStatus: {self.job_text("campaign")}\n\nMessage:\n{preview}',reply_markup=kb([[('✍️ Set message','message'),('⏱ Interval','interval')],[('⌛ Duration','duration'),('▶️ New campaign','campaign_prepare')],[('⏸ Stop','stop:campaign'),('⏯ Resume','resume:campaign')],back()]))

    async def join_menu(self, message):
        await message.reply_text(f'🔗 JOIN APPROVED GROUPS\nEach selected account is queued for each selected group. Requests may need group-admin approval.\nInterval: {int(self.store.get("join_interval"))} seconds\nStatus: {self.job_text("join")}',reply_markup=kb([[('⏱ Join interval','join_interval'),('▶️ Start join queue','join_prepare')],[('⏸ Stop','stop:join'),('⏯ Resume','resume:join')],back()]))

    def can_run(self, kind):
        wait=float(self.store.get('flood_until') or 0)-time.time()
        if wait>0: raise ValueError(f'Telegram requested a cooldown. Wait at least {int(wait)+1} more seconds.')
        other='join' if kind=='campaign' else 'campaign'
        j=self.store.job(other)
        if j and j['status']=='running': raise ValueError('Stop the other job first; join and campaign jobs cannot run together.')

    async def buttons(self,update,context):
        q=update.callback_query; await q.answer()
        if not is_admin(update,self.admin): return
        d=q.data or ''; m=q.message
        try:
            if d=='home':
                await self.clear_state(); await m.reply_text('🚀 ULTRA PROMOTION BOT',reply_markup=home_keyboard())
            elif d=='cancel':
                await self.clear_state(); await m.reply_text('Cancelled.',reply_markup=home_keyboard())
            elif d=='help':
                await m.reply_text('Only the configured admin can use this bot in private chat. Add your accounts, add groups that approved promotions, join them if needed, set a message, interval and duration, then start. Every account takes a turn for each group. After all pairs are attempted, the campaign ends; it does not repeat automatically.',reply_markup=kb([back()]))
            elif d.startswith('accounts:'): await self.accounts_menu(m,max(0,int(d.split(':')[1])))
            elif d.startswith('groups:'): await self.groups_menu(m,max(0,int(d.split(':')[1])))
            elif d.startswith(('atoggle:','aremove:')):
                action,uid,page=d.split(':'); uid=int(uid); page=int(page)
                if action=='atoggle': self.store.toggle_account(uid)
                else: await self.manager.remove(uid)
                await self.accounts_menu(m,page)
            elif d.startswith(('gtoggle:','gremove:')):
                action,gid,page=d.split(':'); gid=int(gid); page=int(page)
                if action=='gtoggle': self.store.toggle_group(gid)
                else: self.store.remove_group(gid)
                await self.groups_menu(m,page)
            elif d=='login': await self.prompt(m,'phone','Send the account phone number including country code, for example +919876543210. You can cancel at any time.')
            elif d=='import': await self.prompt(m,'import','Send a Telethon StringSession as text, or upload a Telethon .session file as a document. These grant full account access. Use only sessions for accounts you own. Messages are deleted where possible, but Telegram chat delivery is not end-to-end encrypted.')
            elif d=='gadd': await self.prompt(m,'groups','Send approved group links, one per line, or upload a UTF-8 .txt file. By adding them, you confirm the group admins permit your promotions. Supports @username, t.me/username and invite links. Maximum 50.')
            elif d=='campaign': await self.campaign_menu(m)
            elif d=='join': await self.join_menu(m)
            elif d in ('message','welcome_text'):
                await self.prompt(m,d,'Send the '+('promotion message' if d=='message' else 'welcome reply')+' as plain text (up to 4,000 characters).')
            elif d in ('interval','duration','join_interval'):
                if d=='interval': prompt='Send the delay between campaign attempts in minutes (1–1440). Example: 5.'
                elif d=='duration': prompt='Send the campaign duration in minutes (1–43200). Example: 1440 for 24 hours.'
                else: prompt='Send the delay between group join attempts in seconds (30–86400).'
                await self.prompt(m,d,prompt)
            elif d=='welcome':
                txt=self.store.get('welcome'); enabled=self.store.get('welcome_enabled')=='1'
                preview=txt[:200]+'…' if len(txt)>200 else (txt or '(not set)')
                await m.reply_text(f'💬 WELCOME REPLY\nStatus: {"ON" if enabled else "OFF"}\nA reply is sent at most once per sender per account every 24 hours, only after an incoming private message.\n\n{preview}',reply_markup=kb([[('✍️ Set text','welcome_text'),('🔄 On / off','welcome_toggle')],back()]))
            elif d=='welcome_toggle':
                if self.store.get('welcome_enabled')!='1' and not self.store.get('welcome').strip(): raise ValueError('Set a welcome reply first.')
                self.store.set('welcome_enabled','0' if self.store.get('welcome_enabled')=='1' else '1')
                await m.reply_text('Welcome reply updated.',reply_markup=kb([[('💬 Welcome','welcome')],back()]))
            elif d in ('campaign_prepare','join_prepare'):
                kind='campaign' if d.startswith('campaign') else 'join'
                self.can_run(kind)
                active=self.store.job(kind)
                if active and active['status']=='running': raise ValueError('This job is already running.')
                accounts=self.store.accounts(True); groups=self.store.groups(True)
                if not accounts or not groups: raise ValueError('Select at least one account and one approved group.')
                if kind=='campaign' and not self.store.get('message').strip(): raise ValueError('Set the campaign message first.')
                await m.reply_text(f'Confirm {kind}: {len(accounts)} accounts × {len(groups)} approved groups = {len(accounts)*len(groups)} attempts. Accounts take turns, one attempt at a time. Only continue if group admins allow the activity.',reply_markup=kb([[('✅ Confirm',f'confirm:{kind}'),('✖️ Cancel','home')]]))
            elif d.startswith('confirm:'):
                kind=d.split(':')[1]
                if kind not in ('campaign','join'): raise ValueError('Invalid job.')
                self.can_run(kind)
                current=self.store.job(kind)
                if current and current['status']=='running': raise ValueError('Job is already running.')
                acc=self.store.accounts(True); groups=self.store.groups(True)
                if not acc or not groups or (kind=='campaign' and not self.store.get('message').strip()): raise ValueError('Settings changed; configure the job again.')
                now=time.time(); ends=now+int(self.store.get('duration')) if kind=='campaign' else 0
                self.store.new_job(kind,make_pairs(acc,groups),ends,now); await self.scheduler.start(kind)
                await m.reply_text(f'✅ {kind.title()} started.',reply_markup=kb([[('📣 Campaign','campaign'),('🔗 Join','join')],back()]))
            elif d.startswith('stop:'):
                kind=d.split(':')[1]
                if kind not in ('campaign','join'): raise ValueError('Invalid job.')
                await self.scheduler.stop(kind); await m.reply_text(f'⏸ {kind.title()} stopped. You can resume the remaining queue while it is still within its duration.',reply_markup=kb([back()]))
            elif d.startswith('resume:'):
                kind=d.split(':')[1]
                if kind not in ('campaign','join'): raise ValueError('Invalid job.')
                self.can_run(kind); job=self.store.job(kind)
                if not job or job['status'] not in ('stopped','flood_wait','error'): raise ValueError('No stopped job to resume.')
                if kind=='campaign' and time.time()>=job['ends_at']: raise ValueError('Campaign duration has expired; start a new campaign.')
                self.store.update_job(kind,status='running'); await self.scheduler.start(kind)
                await m.reply_text(f'▶️ {kind.title()} resumed.',reply_markup=kb([back()]))
            else: await m.reply_text('Unknown action. Press /start.')
        except ValueError as e: await m.reply_text(str(e),reply_markup=kb([back()]))
        except Exception:
            log.exception('Admin action failed')
            await m.reply_text('Action failed. Check the service logs.',reply_markup=kb([back()]))

    async def delete_sensitive(self, message):
        try: await message.delete()
        except Exception: pass

    async def finish_login(self, client, message):
        uid,name=await self.manager.attach(client)
        self.login_client=None; self.state=None; self.phone=None; self.phone_hash=None
        await message.reply_text(f'✅ Added account {name} ({uid}).',reply_markup=kb([[('👤 Accounts','accounts:0')],back()]))

    async def text(self,update,context):
        if not is_admin(update,self.admin) or not self.state: return
        m=update.message; value=(m.text or '').strip(); state=self.state
        if state in ('phone','code','password','import'): await self.delete_sensitive(m)
        try:
            if state=='phone':
                if not re.fullmatch(r'\+[1-9][0-9]{6,14}',value): raise ValueError('Use an international phone number, starting with +.')
                c=self.manager.fresh(); self.login_client=c; self.phone=value
                await c.connect(); sent=await c.send_code_request(value); self.phone_hash=sent.phone_code_hash; self.state='code'
                await m.reply_text('Send the Telegram login code. If Telegram blocks a code sent in chat, enter the digits separated by spaces. The message will be deleted where possible.',reply_markup=kb([[('✖️ Cancel','cancel')]]))
            elif state=='code':
                code=re.sub(r'[\s-]','',value)
                if not code.isdigit(): raise ValueError('Send only the login code digits.')
                try: await self.login_client.sign_in(self.phone,code,phone_code_hash=self.phone_hash)
                except errors.SessionPasswordNeededError:
                    self.state='password'; await m.reply_text('This account uses two-step verification. Send its password; the message will be deleted where possible.',reply_markup=kb([[('✖️ Cancel','cancel')]])); return
                await self.finish_login(self.login_client,m)
            elif state=='password':
                await self.login_client.sign_in(password=value); await self.finish_login(self.login_client,m)
            elif state=='import':
                c=self.manager.fresh(value); self.login_client=c; await c.connect()
                if not await c.is_user_authorized(): raise ValueError('Session is not authorized.')
                await self.finish_login(c,m)
            elif state=='groups':
                await self.add_groups(m,value)
            elif state in ('message','welcome_text'):
                if not value or len(value)>4000: raise ValueError('Text must be 1–4,000 characters.')
                self.store.set('message' if state=='message' else 'welcome',value); self.state=None
                await m.reply_text('✅ Saved.',reply_markup=home_keyboard())
            elif state in ('interval','duration','join_interval'):
                num=int(value)
                low,high=(30,86400) if state=='join_interval' else ((1,43200) if state=='duration' else (1,1440))
                if not low<=num<=high: raise ValueError(f'Enter a number from {low} to {high}.')
                self.store.set(state,num if state=='join_interval' else num*60); self.state=None
                await m.reply_text('✅ Saved.',reply_markup=home_keyboard())
        except errors.PhoneCodeInvalidError: await m.reply_text('That login code is invalid. Try again or cancel.')
        except errors.PhoneCodeExpiredError:
            await self.clear_state(); await m.reply_text('Code expired. Start phone login again.',reply_markup=home_keyboard())
        except errors.PasswordHashInvalidError: await m.reply_text('Incorrect two-step password. Try again or cancel.')
        except errors.FloodWaitError as e:
            self.store.set('flood_until',str(time.time()+int(e.seconds))); await self.clear_state()
            await m.reply_text(f'Telegram requested a wait of {e.seconds} seconds. Try again after that.',reply_markup=home_keyboard())
        except ValueError as e:
            # Do not echo session input or login credentials in error messages.
            if state in ('import','phone','code','password') and state!='phone':
                await self.clear_state(); await m.reply_text('Could not use that login or session. Try again.',reply_markup=home_keyboard())
            else: await m.reply_text(str(e))
        except Exception:
            # Avoid exception details: Telegram libraries can include user input in errors.
            log.warning('Input operation failed (%s)',state)
            await self.clear_state(); await m.reply_text('Could not complete that action. Check your settings and try again.',reply_markup=home_keyboard())

    async def add_groups(self,m,value):
        values=[x.strip() for x in value.splitlines() if x.strip()]
        if not values: raise ValueError('Send at least one group link.')
        links=[normalize_link(v) for v in values]
        existing={x['link'] for x in self.store.groups()}
        if len(existing | set(links))>50: raise ValueError('Maximum 50 groups; none were added.')
        for link in links: self.store.add_group(link)
        self.state=None
        await m.reply_text(f'✅ Added {len(set(links)-existing)} approved group(s).',reply_markup=kb([[('👥 Groups','groups:0')],back()]))

    async def document(self,update,context):
        if not is_admin(update,self.admin) or self.state not in ('groups','import'): return
        m=update.message; doc=m.document; name=doc.file_name or ''
        if not doc.file_size or doc.file_size>2*1024*1024: await m.reply_text('File must be under 2 MB.'); return
        if self.state=='groups' and not name.lower().endswith('.txt'): await m.reply_text('Send a .txt file of links.'); return
        if self.state=='import' and not name.lower().endswith('.session'): await m.reply_text('Send a Telethon .session file or a StringSession as text.'); return
        if self.state=='import': await self.delete_sensitive(m)
        state=self.state
        try:
            with tempfile.TemporaryDirectory(prefix='upb-',dir=os.getenv('DATA_DIR','/data')) as tmp:
                path=Path(tmp)/('upload.session' if state=='import' else 'groups.txt')
                file=await doc.get_file(); await file.download_to_drive(custom_path=path); os.chmod(path,0o600)
                if path.stat().st_size>2*1024*1024: raise ValueError('File is too large.')
                if state=='groups': await self.add_groups(m,path.read_text(encoding='utf-8-sig'))
                else:
                    c=TelegramClient(str(path),self.manager.api_id,self.manager.api_hash,flood_sleep_threshold=0,request_retries=0)
                    await c.connect()
                    try:
                        if not await c.is_user_authorized(): raise ValueError('Session is not authorized.')
                        string=StringSession.save(c.session)
                    finally: await c.disconnect()
                    live=self.manager.fresh(string); self.login_client=live; await live.connect()
                    await self.finish_login(live,m)
        except Exception:
            log.warning('Document operation failed (%s)',state)
            await self.clear_state(); await m.reply_text('Could not import the file. Confirm its format and try again.',reply_markup=home_keyboard())


def main():
    token,admin,api_id,api_hash,key=env()
    os.umask(0o077)
    data=Path(os.getenv('DATA_DIR','/data')); data.mkdir(parents=True,exist_ok=True)
    store=Store(data/'ultra.sqlite3',key); manager=AccountManager(store,api_id,api_hash); bot=Bot(store,manager,admin)
    app=Application.builder().token(token).post_init(bot.setup).post_shutdown(bot.shutdown).concurrent_updates(False).build()
    app.add_handler(CommandHandler('start',bot.start,filters=filters.ChatType.PRIVATE))
    app.add_handler(CallbackQueryHandler(bot.buttons))
    app.add_handler(MessageHandler(filters.Document.ALL & filters.ChatType.PRIVATE,bot.document))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND & filters.ChatType.PRIVATE,bot.text))
    app.run_polling(allowed_updates=Update.ALL_TYPES,drop_pending_updates=False)

if __name__=='__main__': main()
