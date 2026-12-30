# Ledger

Shared expense tracker for trips and daily life: split costs, scan receipts, and see who owes whom.

- **Shared books**: sign in with a code sent by email, no password
- **Flexible splitting**: several payers, equal or set shares, defaults per category
- **Any currency**: the reference rate for the day is filled in and can be changed
- **Receipts**: add a photo, and the items are read overnight and compared with the total you typed. Your total always counts
- **Your data**: photos go to your own Google Drive, backups to your own email, and every book downloads as JSON or CSV

Built with FastAPI, DuckDB and plain JavaScript. Receipts are read on your own server with PP-OCRv6.

## Run it

Needs Python 3.13.

```bash
python3.13 -m venv .venv && .venv/bin/pip install -r requirements.txt -r requirements-dev.txt
```

```bash
.venv/bin/python dev.py
```

It prints links that sign you in, for this computer and for a phone on the same WiFi. Keep them private.

## Set up email

Create a Gmail [app password](https://myaccount.google.com/apppasswords), then run this and start the app again:

```bash
.venv/bin/python dev.py mail
```

This turns on sign-in codes and a daily backup. To let someone in, add their email to a book.

## Set up Google Drive

Optional. Without it, photos stay on the server, up to 500 MB. The app only sees files it created.

1. Open [Google Auth Platform, personal mode](https://console.cloud.google.com/auth/overview/personal). Choose a new project and **Desktop app**.
2. Keep the window with the client ID and secret open. The secret is shown only once.
3. Run this, paste both, and allow access in the browser:

```bash
.venv/bin/python dev.py drive
```

4. If it says Drive is off, open the link it prints, press **Enable**, wait a minute and press Enter. Then start the app again.

## Deploy

```bash
docker compose up -d --build
```

The app listens on `127.0.0.1:8001`, so put an HTTPS proxy in front of it. It is limited to 0.75 CPU and 450 MB of RAM. The image takes about 340 MB of disk.

If Caddy runs in another Compose project on the same server, set that project's network in `docker-compose.web.yml` and use both files:

```bash
docker compose -f docker-compose.yml -f docker-compose.web.yml up -d --build
```

Then add this to the site in your `Caddyfile`, above its other `reverse_proxy`:

```text
@ledger path /tool/ledger /tool/ledger/* /api/ledger/*
reverse_proxy @ledger ledger:8000
```

After each update, remove old images and the build cache. This cleans the whole server, but keeps images in use and all data:

```bash
docker image prune -f && docker builder prune -af
```

## Settings

These go in `.env`, which is never committed. The two setup commands fill in most of them.

| Name | Purpose |
|---|---|
| `LEDGER_ADMIN_EMAIL` | Can always sign in and sees the receipt queue |
| `LEDGER_ALLOWED_EMAILS` | Others who may sign in, separated by commas |
| `LEDGER_SMTP_URL`, `LEDGER_MAIL_FROM` | Mail server and sender |
| `LEDGER_BACKUP_TO` | Receives the daily backup |
| `LEDGER_READ_AT` | When receipts are read, `22:00 Europe/Copenhagen` by default, or `now` |
| `LEDGER_DRIVE_*` | Google Drive access |

## Restore a backup

Restoring only works into an empty ledger. Stop the app first:

```bash
docker compose run --rm -T ledger python -m projects.ledger.backup < ledger-2026-12-25.json.gz
```

Backups do not include photos.

## Test

Needs Node 22 or newer.

```bash
.venv/bin/python -m pytest -q
```

To check that a small server can handle reading receipts, run `bash server-test/run.sh` on it.

## Credits

Text recognition models from [PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR), converted by [RapidOCR](https://github.com/RapidAI/RapidOCR), Apache 2.0. Exchange rates from [Frankfurter](https://frankfurter.dev).
