# DarzDrive

DarzDrive is a personal cloud drive backed by a Telegram storage channel. File bytes stay in Telegram; Turso stores searchable metadata and Telegram message IDs. The web app supports channel-history synchronization, uploads, previews, streaming, and downloads.

## Configuration

Copy `.env.example` to `.env` and set:

- `API_ID`, `API_HASH`, and `BOT_TOKEN` for the connected Kurigram client.
- `CHANNEL_ID` to your storage channel (the bot must be an administrator).
- `ADMIN_PASS` to a strong private password. Admin actions fail closed if it is unset.
- `VAULT_SECRET` (optional) to a unique, long random key to enable the encrypted Private Vault. Back it up securely; changing it makes existing vault metadata unreadable. Set `VAULT_COOKIE_SECURE=false` only for local HTTP development.
- `AUTH_COOKIE_SECURE` controls the registered-account session cookie; keep it `true` in production and set it to `false` only for local HTTP development.
- `TURSO_DATABASE_URL` and `TURSO_AUTH_TOKEN` for the existing Turso database.

Do not commit `.env` or send these credentials to clients. On startup, DarzDrive applies versioned, idempotent account/session migrations and adds drive metadata columns and indexes without removing existing file records. Existing records without a channel ID are not shown in the personal drive; legacy share tokens attached to those rows are invalidated. Every file receives a unique, random 20-character uppercase-letter/digit public ID; existing records are assigned one during migration. Database row IDs remain internal.

The initial account API provides registration, username/email login, logout and current-session lookup at `/api/auth/register`, `/api/auth/login`, `/api/auth/logout` and `/api/auth/me`. Accounts receive random seven-digit numeric IDs; passwords are stored as salted scrypt hashes, and session tokens are stored as hashes and issued in HttpOnly, SameSite cookies. New accounts are not automatically email- or phone-verified. Password recovery and guest accounts are not implemented yet.

This is the account/authentication foundation only: existing drive and administrative endpoints still use the legacy `ADMIN_PASS` model and are not yet isolated by registered-user ownership. Do not expose this deployment as a multi-user service until ownership checks and the remaining account-aware UI/API migration are completed.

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

Open the site, enter `ADMIN_PASS` with the key button to load the protected drive data, then choose **Sync now** to import channel history. On first run DarzDrive scans historical messages; subsequent syncs use a Turso-persisted message checkpoint. DarzDrive also indexes new channel media and edits from Telegram updates. The dashboard starts a catch-up sync after service startup, making missed updates recoverable after a Render restart. Use the adjacent full-scan control to reconcile history and deleted messages. Sync status includes actionable Telegram/database errors and progress. Existing records from the pre-channel-ID schema are assigned to the configured storage channel at startup and trigger a full Telegram history reconciliation.

Uploads from the web drive are sent to the configured channel and indexed with a random public file ID and a separate Telegram message reference. Use the folder selector to browse folders; folder paths can also be stored in Telegram message captions with `Folder: /path/to/folder`.

The drive marks indexed files as missing when Telegram reports their channel messages deleted. A full scan can reconcile records deleted while the service was offline. The dashboard provides category navigation, search, folder/date filtering, sort and view modes, favorites, batch selection, and bulk actions. Image previews stream directly from Telegram; video thumbnails use Telegram-provided thumbnails first, with an FFmpeg seek-based thumbnail fallback when installed.

The optional Private Vault encrypts file metadata with AES-GCM before storing it in Turso. Unlock keys are verified server-side and never persisted by the browser; authenticated vault sessions use HttpOnly, SameSite cookies and expire after 12 hours. Configure `VAULT_SECRET` before moving files into the vault, and keep it stable and backed up. Files and thumbnails remain in Telegram/the local thumbnail cache; the vault protects metadata and access through DarzDrive, not Telegram channel administrators or direct Telegram access.

The bot must be able to access the configured channel for history and updates. This environment has no Telegram credentials, so actual bot channel access cannot be confirmed by local tests. If the bot receives a channel-access/history error, grant it channel membership/admin access and verify `CHANNEL_ID`; an authorized user-session fallback would require Telegram API ID/hash, a phone number, one-time login code, and possibly the account's 2FA password, plus secure persistent session storage.

## API

| Endpoint | Method | Purpose |
| --- | --- | --- |
| `/api/files?all_files=true` | `GET` | Protected channel file listing and category/folder statistics; requires `x-auth: <ADMIN_PASS>` |
| `/api/files/by-message/{message_id}` | `GET` | Get a file and same-folder siblings |
| `/api/auth/register` | `POST` | Create an account with username, email, optional phone, password and `confirm_password` |
| `/api/auth/login` | `POST` | Create an HttpOnly account session using `identifier` and `password` |
| `/api/auth/logout` | `POST` | Revoke the current account session |
| `/api/auth/me` | `GET` | Return the current authenticated account |
| `/api/sync` | `POST` | Start incremental sync; `?full_scan=true` reconciles all history; requires `x-auth: <ADMIN_PASS>` |
| `/api/sync/status` | `GET` | Read sync progress; requires `x-auth: <ADMIN_PASS>` |
| `/api/upload` | `POST` | Upload a file; requires `x-auth: <ADMIN_PASS>` |
| `/api/files/{file_id}/favorite` | `PATCH` | Persist favorite state; requires `x-auth: <ADMIN_PASS>` |
| `/api/files/bulk-move` | `POST` | Move indexed records to a folder; requires `x-auth: <ADMIN_PASS>` |
| `/api/vault/*` | Various | Encrypted vault APIs; unlock uses a server-set secret and an HttpOnly session cookie |
| `/stream/{message_id}` | `GET`, `HEAD` | Preview/stream Telegram media with byte-range support |
| `/stream/{message_id}/{filename}?dl=1` | `GET`, `HEAD` | Download Telegram media |

File access uses message IDs from the configured channel; no course or batch tokens are used by the frontend.
