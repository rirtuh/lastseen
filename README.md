# Telegram Last Seen Bot

This project runs a Telegram bot that polls Telegram for bot updates and uses a
Telethon user session for QR login, last-seen checks, and profile-photo lookup.
The Telegram user session is encrypted with Fernet and stored in Firebase
Realtime Database.

## Requirements

- Python 3.14
- The packages listed in `requirements.txt`
- Telegram API credentials and bot token
- A Firebase service-account credential and Realtime Database URL
- A persistent Fernet key for the encrypted Telegram session

## Configuration

Set these environment variables before starting the process:

| Variable | Purpose |
| --- | --- |
| `API_ID` | Telegram API ID (integer) |
| `API_HASH` | Telegram API hash |
| `BOT_TOKEN` | Telegram bot token |
| `GROUP_ID` | Allowed group ID (integer) |
| `FERNET_KEY` | Fernet key used to encrypt the saved Telegram session |
| `FIREBASE_CREDENTIALS_JSON` | Firebase service-account JSON as a JSON string |
| `DATABASE_URL` | Firebase Realtime Database URL |

Do not put credentials in source files or commit `.env` files or Firebase
service-account JSON. In Heroku, add each value through the app's **Settings >
Config Vars** page. Paste the complete service-account JSON as the value of
`FIREBASE_CREDENTIALS_JSON`; do not commit that file.

Keep `FERNET_KEY` stable while reusing the existing encrypted Firebase session.
Changing it makes that saved session unreadable; after configuring a new key,
log in again with `/login` to save a new session.

## Run locally

Install dependencies and set the variables above in the process environment,
then run:

```powershell
python -m pip install -r requirements.txt
python lastseen.py
```

## Heroku

The `Procfile` declares a continuously running `worker` process; this bot does
not serve HTTP requests. Deploy the project with the Heroku Python buildpack and
scale the worker only after setting all required Config Vars. A worker dyno
must be running for the bot to poll Telegram.

## Commands

- `/start` — show bot instructions
- `/login` — start QR-based Telegram login in the configured group
- `/cancel` — cancel a private-chat login flow
- `/status` — show whether a Telegram user session is active
- `/myid` — show the current group ID
- `/check @username` — show the user's last-seen status
- `/check prof @username` — show up to ten profile photos
