"""SQLite storage. Telegram session strings are always encrypted at rest."""
import json
import sqlite3
from pathlib import Path
from cryptography.fernet import Fernet


class Store:
    def __init__(self, path, key):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.cipher = Fernet(key.encode() if isinstance(key, str) else key)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS accounts(id INTEGER PRIMARY KEY, name TEXT NOT NULL, secret BLOB NOT NULL, selected INTEGER NOT NULL DEFAULT 1);
        CREATE TABLE IF NOT EXISTS groups(id INTEGER PRIMARY KEY AUTOINCREMENT, link TEXT NOT NULL UNIQUE, selected INTEGER NOT NULL DEFAULT 1);
        CREATE TABLE IF NOT EXISTS replies(account_id INTEGER NOT NULL, sender_id INTEGER NOT NULL, sent_at REAL NOT NULL, PRIMARY KEY(account_id,sender_id));
        CREATE TABLE IF NOT EXISTS jobs(kind TEXT PRIMARY KEY, status TEXT NOT NULL, items TEXT NOT NULL, position INTEGER NOT NULL, next_at REAL NOT NULL, ends_at REAL NOT NULL, sent INTEGER NOT NULL DEFAULT 0, failed INTEGER NOT NULL DEFAULT 0);
        ''')
        self.db.commit()
        for k, v in {'interval':'300', 'duration':'86400', 'join_interval':'60', 'welcome':'', 'welcome_enabled':'0', 'message':'', 'flood_until':'0'}.items():
            self.db.execute('INSERT OR IGNORE INTO settings VALUES (?,?)', (k,v))
        self.db.commit()

    def get(self, key):
        row = self.db.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
        return row[0] if row else ''

    def set(self, key, value):
        self.db.execute('INSERT OR REPLACE INTO settings VALUES (?,?)', (key, str(value))); self.db.commit()

    def accounts(self, selected=False):
        return self.db.execute('SELECT id,name,selected FROM accounts' + (' WHERE selected=1' if selected else '') + ' ORDER BY id').fetchall()

    def account(self, uid):
        row = self.db.execute('SELECT * FROM accounts WHERE id=?', (uid,)).fetchone()
        if not row: return None
        return dict(row) | {'session': self.cipher.decrypt(row['secret']).decode('utf-8')}

    def put_account(self, uid, name, session):
        existing = self.db.execute('SELECT 1 FROM accounts WHERE id=?', (uid,)).fetchone()
        if not existing and len(self.accounts()) >= 100:
            raise ValueError('The 100-account limit has been reached.')
        secret = self.cipher.encrypt(session.encode())
        self.db.execute('INSERT INTO accounts(id,name,secret) VALUES (?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name, secret=excluded.secret', (uid,name,secret))
        self.db.commit()

    def toggle_account(self, uid):
        self.db.execute('UPDATE accounts SET selected=1-selected WHERE id=?', (uid,)); self.db.commit()

    def remove_account(self, uid):
        self.db.execute('DELETE FROM accounts WHERE id=?', (uid,)); self.db.execute('DELETE FROM replies WHERE account_id=?', (uid,)); self.db.commit()

    def groups(self, selected=False):
        return self.db.execute('SELECT * FROM groups' + (' WHERE selected=1' if selected else '') + ' ORDER BY id').fetchall()

    def group(self, gid):
        return self.db.execute('SELECT * FROM groups WHERE id=?', (gid,)).fetchone()

    def add_group(self, link):
        if not self.db.execute('SELECT 1 FROM groups WHERE link=?',(link,)).fetchone() and len(self.groups())>=50:
            raise ValueError('Maximum 50 groups.')
        self.db.execute('INSERT OR IGNORE INTO groups(link) VALUES (?)',(link,)); self.db.commit()

    def toggle_group(self, gid):
        self.db.execute('UPDATE groups SET selected=1-selected WHERE id=?',(gid,)); self.db.commit()

    def remove_group(self, gid):
        self.db.execute('DELETE FROM groups WHERE id=?',(gid,)); self.db.commit()

    def job(self, kind):
        row = self.db.execute('SELECT * FROM jobs WHERE kind=?',(kind,)).fetchone()
        if not row: return None
        d=dict(row); d['items']=json.loads(d['items']); return d

    def new_job(self, kind, items, ends_at, now):
        self.db.execute('INSERT OR REPLACE INTO jobs(kind,status,items,position,next_at,ends_at,sent,failed) VALUES (?,\'running\',?,0,?,?,0,0)',(kind,json.dumps(items),now,ends_at)); self.db.commit()

    def update_job(self, kind, **fields):
        allowed={'status','position','next_at','sent','failed'}
        if not fields or not set(fields)<=allowed: raise ValueError('Invalid job update')
        self.db.execute('UPDATE jobs SET '+','.join(k+'=?' for k in fields)+' WHERE kind=?',(*fields.values(),kind)); self.db.commit()

    def reply_due(self, account_id, sender_id, now, cooldown=86400):
        row=self.db.execute('SELECT sent_at FROM replies WHERE account_id=? AND sender_id=?',(account_id,sender_id)).fetchone()
        return not row or now-row[0]>=cooldown

    def mark_reply(self, account_id, sender_id, now):
        self.db.execute('INSERT OR REPLACE INTO replies VALUES (?,?,?)',(account_id,sender_id,now)); self.db.commit()
