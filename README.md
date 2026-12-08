# DarzDrive

DarzDrive is a personal cloud drive backed by a Telegram storage channel. File bytes stay in Telegram; Turso stores searchable metadata and Telegram message IDs. The web app supports channel-history synchronization, uploads, previews, streaming, and downloads.

## Configuration

Copy `.env.example` to `.env` and set:

- `API_ID`, `API_HASH`, and `BOT_TOKEN` for the connected Kurigram client.
- `CHANNEL_ID` to your storage channel (the bot must be an administrator).
- `ADMIN_PASS` to a strong private password. Admin actions fail closed if it is unset.
- `VAULT_SECRET` (optional) to a unique, long random key to enable the encrypted Private Vault. Back it up securely; changing it makes existing vault metadata unreadable. Set `VAULT_COOKIE_SECURE=false` only for local HTTP development.
- `TURSO_DATABASE_URL` and `TURSO_AUTH_TOKEN` for the existing Turso database.

Do not commit `.env` or send these credentials to clients. On startup, DarzDrive adds metadata columns and indexes without removing existing file records. Existing records without a channel ID are not shown in the personal drive; legacy share tokens attached to those rows are invalidated.

## Run locally

```sh
pip install -r requirements.txt
cd frontend
npm ci
npm run build
cd ..
python main.py
```

The service listens on `PORT` (default `3005`). The React build in `dist/` is served by FastAPI.

## Use the drive

Open the site, enter `ADMIN_PASS` with the key button, then choose **Sync now** to import channel history. On first run DarzDrive scans historical messages; subsequent syncs use a Turso-persisted message checkpoint. DarzDrive also indexes new channel media and edits from Telegram updates. The dashboard starts a catch-up sync after service startup, making missed updates recoverable after a Render restart. Use the adjacent full-scan control to reconcile history and deleted messages. Sync status includes actionable Telegram/database errors and progress.

Uploads from the web drive are sent to the configured channel and indexed by the returned Telegram message ID. Use the folder selector to browse folders; folder paths can also be stored in Telegram message captions with `Folder: /path/to/folder`.

The drive marks indexed files as missing when Telegram reports their channel messages deleted. A full scan can reconcile records deleted while the service was offline. The dashboard provides category navigation, search, folder/date filtering, sort and view modes, favorites, batch selection, and bulk actions. Image previews stream directly from Telegram; video thumbnails use Telegram-provided thumbnails first, with an FFmpeg seek-based thumbnail fallback when installed.

The optional Private Vault encrypts file metadata with AES-GCM before storing it in Turso. Unlock keys are verified server-side and never persisted by the browser; authenticated vault sessions use HttpOnly, SameSite cookies and expire after 12 hours. Configure `VAULT_SECRET` before moving files into the vault, and keep it stable and backed up. Files and thumbnails remain in Telegram/the local thumbnail cache; the vault protects metadata and access through DarzDrive, not Telegram channel administrators or direct Telegram access.

The bot must be able to access the configured channel for history and updates. This environment has no Telegram credentials, so actual bot channel access cannot be confirmed by local tests. If the bot receives a channel-access/history error, grant it channel membership/admin access and verify `CHANNEL_ID`; an authorized user-session fallback would require Telegram API ID/hash, a phone number, one-time login code, and possibly the account's 2FA password, plus secure persistent session storage.

## API

| Endpoint | Method | Purpose |
| --- | --- | --- |
| `/api/files?all_files=true` | `GET` | List channel files with category/folder summaries, duplicate counts, and missing-message status |
| `/api/files/by-message/{message_id}` | `GET` | Get a file and same-folder siblings |
| `/api/sync` | `POST` | Start incremental sync; `?full_scan=true` reconciles all history; requires `x-auth: <ADMIN_PASS>` |
| `/api/sync/status` | `GET` | Read sync progress; requires `x-auth: <ADMIN_PASS>` |
| `/api/upload` | `POST` | Upload a file; requires `x-auth: <ADMIN_PASS>` |
| `/api/files/{file_id}/favorite` | `PATCH` | Persist favorite state; requires `x-auth: <ADMIN_PASS>` |
| `/api/files/bulk-move` | `POST` | Move indexed records to a folder; requires `x-auth: <ADMIN_PASS>` |
| `/api/vault/*` | Various | Encrypted vault APIs; unlock uses a server-set secret and an HttpOnly session cookie |
| `/stream/{message_id}` | `GET`, `HEAD` | Preview/stream Telegram media with byte-range support |
| `/stream/{message_id}/{filename}?dl=1` | `GET`, `HEAD` | Download Telegram media |

File access uses message IDs from the configured channel; no course or batch tokens are used by the frontend.
