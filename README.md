<div align="center">
<img src="assets/banner.svg" alt="Ultra Promotion Bot banner" width="950">

# 🚀 Ultra Promotion Bot

**One admin. Up to 100 accounts. One carefully timed queue.**

A Telegram control panel for scheduled promotions in groups that have approved them.

[Quick start](#-quick-start) · [How rotation works](#-how-rotation-works) · [Admin panel](#-admin-panel) · [Deploy](#-deployment) · [Security](#-session--security-advice) · [FAQ](#-faq)

</div>

---

## ✨ What's inside

- 👑 **Single-admin access** — only the configured Telegram user ID can use the control bot, and only in a private chat.
- 👤 **Up to 100 user accounts** — sign in with a phone number and login code (including two-step verification) or import a Telethon StringSession / `.session` file.
- 👥 **Up to 50 approved groups** — add public usernames, Telegram links or invite links by text or `.txt` file; select groups with buttons.
- 🔗 **Join queue** — make each selected account join each selected group, one attempt at a time, with its own interval. Private-group join requests may need an admin to approve them.
- 🔁 **Account rotation** — the accounts take turns for each group with a configurable delay between attempts.
- ⏱️ **Campaign controls** — set message, interval and maximum duration; start, stop, and resume a saved queue.
- 💬 **Welcome replies** — optionally reply when someone privately messages one of your connected accounts.
- 🔐 **Encrypted sessions** — account sessions are encrypted before they are stored in SQLite.
- 🐳 **Docker friendly** — run as a single long-lived worker; no inbound port is required.

> Add only groups whose administrators have agreed to your accounts joining and sending the planned promotions. Group permission is an operator attestation; the bot cannot verify that agreement automatically.

## 🔄 How rotation works

Suppose three accounts and two approved groups are selected, with a **5-minute interval**:

```text
Now          Account 1 → Group A
+5 minutes   Account 2 → Group A
+10 minutes  Account 3 → Group A
+15 minutes  Account 1 → Group B
+20 minutes  Account 2 → Group B
+25 minutes  Account 3 → Group B
```

The scheduler goes through **all selected accounts for the first group**, then moves to the next group. There is one global queue, not 100 parallel senders. The interval is measured after each attempt finishes; errors also consume an interval. Telegram network delays can make the actual gap longer.

The maximum queue size is **100 × 50 = 5,000 attempts**. It runs each account/group pair **once**, not in an automatic loop, and ends when the queue finishes or the configured duration expires—whichever comes first. At five minutes between attempts, 5,000 attempts need roughly 17 days and 9 hours, even before network delays; a 24-hour campaign will not finish that queue.

A queue snapshots the selected account/group IDs when it starts. Removing an account or group makes later attempts for it fail or skip. The message and interval are read from the current settings during the run, so edits affect subsequent attempts. The job is persisted, and a single restarted instance resumes it if it is still running and within the duration. To reduce duplicate posts, an item is marked attempted *before* the send; if the service crashes at that moment, that item may be skipped instead of repeated.

## 🧭 Admin panel

All controls use inline buttons; type or upload content only when prompted.

| Button | What it does |
|:--|:--|
| 👤 Accounts | Login, import a session, select accounts, or remove saved sessions. |
| 👥 Groups | Add/select/remove the approved groups to use. |
| 🔗 Join groups | Set the join interval; start, stop, or resume the selected account/group join queue. |
| 📣 Campaign | Set the message, interval, and duration; start, stop, or resume. |
| 💬 Welcome reply | Set and enable/disable a common reply across accounts. |

A welcome reply is sent only in response to an incoming private message from a non-bot user, and at most once per sender per account per 24 hours. It does not broadcast DMs. The reply cooldown is recorded before the send to avoid duplicate replies; if sending fails, that sender may have to wait for the cooldown.

## 🚀 Quick start

### 1. Gather your credentials

1. Create a **control bot** with [@BotFather](https://t.me/BotFather) and copy its bot token.
2. Find your numeric Telegram user ID and use it as `ADMIN_ID`. Start a private chat with the control bot.
3. Visit [my.telegram.org](https://my.telegram.org/), sign in, and open **API development tools** to obtain your own `API_ID` and `API_HASH`.
4. Install Docker Engine and Docker Compose on your Linux machine or VPS.

Use only accounts that you own or are explicitly authorized to operate.

### 2. Build and run one-time setup

```bash
git clone https://github.com/ChocolateGodex/Ultra-Promotion-Bot.git
cd Ultra-Promotion-Bot
docker compose build
docker compose run --rm ultra-promotion-bot python main.py --setup
```

The interactive wizard asks for the BotFather token, your numeric admin ID, the Telegram API ID and API hash. Secret prompts are hidden. For a new installation, press Enter at the encryption-key prompt to generate a key automatically. No environment variables or `.env` file are needed. Setup saves the credentials and key in `data/config.json` with mode `0600`; **the file contains plaintext secrets**. Keep the folder and backups private. For an existing database, provide the original session encryption key instead—see [Migrating](#-migrating-from-the-environment-variable-version).

Alternatively, set `BOT_TOKEN`, `ADMIN_ID`, `API_ID`, and `API_HASH` at the top of `main.py`; an encryption key will be generated and saved in `data/config.json` on the first run. You can also set `SESSION_ENCRYPTION_KEY` to your existing Fernet key. Values set in `main.py` take precedence over wizard values. **Do not commit a `main.py` containing credentials or publish it to a public repository.** The wizard is safer for a public repository.

### 3. Start the bot

```bash
docker compose up -d
docker compose logs -f ultra-promotion-bot
```

Open your bot in a private Telegram chat and press `/start`. Only the configured Telegram user ID can operate it. Run **exactly one instance** with this token and database; multiple instances may duplicate work or conflict.

For local Python instead of Docker, run `pip install -r requirements.txt`, then `python main.py --setup` and `python main.py`. Data is stored in `./data` relative to the working directory by default. You can change `DATA_DIR` at the top of `main.py` if needed.

### 4. Configure a campaign

1. Open **Accounts** → **Login by phone** or **Import session**. Repeat for your authorized accounts. Toggle account names to select/unselect them.
2. Open **Groups** → **Add approved groups**. Send one group link per line or a UTF-8 `.txt` file, then select the groups you want. Only add groups where this activity is permitted.
3. If accounts aren't already members, open **Join groups**, set a join interval and start the queue. A private-group join request may need manual admin approval. Wait for membership before sending.
4. Open **Campaign** and set your promotion message, the interval in minutes, and the duration in minutes.
5. Select **New campaign** and confirm the attempt count. Use **Stop** and **Resume** as needed.
6. Optionally set and enable a **Welcome reply** for incoming private messages.

Supported group examples:

```text
@my_approved_group
https://t.me/my_approved_group
https://t.me/+INVITE_HASH
https://t.me/joinchat/INVITE_HASH
```

The bot normalizes public usernames and legacy invite links, but two different invite links may still point to the same group. Avoid adding duplicate aliases.

## 🌍 Deployment

This is a **background worker**, not a website. It needs outbound access to Telegram, a persistent data directory and exactly one running instance. The only application Python file is `main.py`; `requirements.txt` lists dependencies and the Docker files define container deployment.

### Docker / Linux VPS

Follow Quick start above. Compose mounts the host `./data` directory at `/app/data`, the application’s default working-directory data folder. Keep the mounted directory private and back it up securely. Run the interactive setup command on the host before starting the service.

### Railway or Render

Use a long-running Docker worker and attach a persistent volume at `/app/data` before setup. The Render blueprint requests a 1 GB disk. Open an interactive shell on the deployed service, run `python main.py --setup`, then restart the worker. Your plan must support a persistent volume and a terminal; otherwise use a Docker host where you can run setup. If your platform cannot start a shell before the worker exits, configure the persistent volume on a suitable host first or use a platform that supports an interactive one-off setup command. No service environment variables are needed. Run one replica only.

### Migrating from the environment-variable version

Stop the old worker first. Back up the existing `data/` directory **and the original `SESSION_ENCRYPTION_KEY`** before changing anything. The database format is unchanged. For Docker Compose, the same host `./data` directory is now mounted at `/app/data` instead of `/data`; for a platform volume, mount the existing volume at `/app/data`, or change `DATA_DIR` in `main.py` to the old `/data` path and keep that mount. Check that `ultra.sqlite3` is present in the selected data folder. Run `python main.py --setup` there and enter the **original encryption key** at the prompt, along with the other credentials. The wizard checks the key against a saved account when one exists. A missing or wrong key will not be replaced silently. Only then restart the worker. If the original key is lost, saved encrypted sessions cannot be recovered; restore a backup or re-add your accounts to a fresh database.

Defaults: five minutes between promotion attempts, 24-hour campaign duration, 60 seconds between group join attempts, and welcome replies off. The promotion interval supports 1–1,440 minutes; campaign duration supports 1–43,200 minutes; join interval supports 30–86,400 seconds.

## 🔐 Session & security advice

- A Telegram user session is effectively full access to that account. Store `data/config.json`, any edited `main.py` with credentials, and backups as secrets. The config file stores the encryption key alongside the encrypted database; this protects against database-only exposure, not a compromise of the whole data directory. Account names, IDs, group links, campaign text and queue state are **not** encrypted in SQLite.
- Login codes, two-step passwords and imported sessions are sent to the control bot in a Telegram private chat, which is **not end-to-end encrypted**. The bot tries to delete sensitive messages after receiving them, but cannot guarantee deletion from Telegram infrastructure, backups, notifications or clients. Prefer a private, trusted environment; never share these credentials with another person.
- Removing an account deletes its saved session from this app but does **not** revoke the Telegram session itself. To revoke it, use Telegram’s active sessions/devices settings. Securely delete any backups or uploaded session files you no longer need.
- The service needs a persistent volume. Losing the database loses the saved sessions, settings and queue. Losing the encryption key makes the encrypted sessions unreadable.
- If Telegram returns `FloodWait`, the whole queue pauses and a global cooldown prevents a new or resumed job until the requested wait has elapsed. The attempted item is skipped; resume the remaining queue afterward. Other errors are skipped and reported by type. Telegram may impose other restrictions; no delivery or account safety is guaranteed.
- Only add authorized groups and respect their rules and Telegram’s terms. Do not use the bot to bypass restrictions or post to groups that have not approved the activity.

## 🧪 Tests

```bash
python -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
python -m unittest discover -s tests -v
```

These tests use mocks and a temporary database; real Telegram login, joining and delivery require your own credentials, accounts and approved test groups.

## ❓ FAQ

**Can I use the same message in all selected groups?** Yes. One message is used for the campaign and each account/group pair is attempted once.

**Will it send to all 100 accounts simultaneously?** No. It processes one account/group pair at a time and waits between attempts.

**Why did a private group not join?** The link may have expired, the account may be restricted, or a join request may require the group admin’s approval. Membership and send permissions are controlled by Telegram and the group.

**Can I use this with Pyrogram sessions?** The import feature accepts Telethon StringSessions and Telethon `.session` files, not arbitrary session formats.

**Can I deploy multiple replicas?** No. This version is deliberately a single-instance app. Multiple instances can conflict and send duplicate messages.

**Can the bot see the group's permission automatically?** No. You must check and maintain group-admin permission yourself.

---
<div align="center">Built for intentional promotion, on your schedule. ✨</div>
