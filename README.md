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

Do not commit `.env` or log secret values. Telegram/Turso credentials are not sent to the frontend; the legacy admin password is supplied only to protected admin endpoints. Account and admin-session tokens are issued only as HttpOnly cookies and stored hashed. On startup, DarzDrive applies versioned, additive account, guest-session, and file-ownership migrations without removing existing file records. Existing records retain their current metadata and remain available to the legacy administrator; they are not assigned to a new account because their Telegram uploader IDs cannot be reliably mapped to DarzDrive accounts. Each file receives a random 20-character uppercase-letter/digit public ID; existing records are assigned one if missing. Database row IDs remain internal.

Registration at `/signup.html` collects a username, email, phone number, and password. A successful registration creates a session and returns a random seven-digit numeric User ID. Passwords are hashed with Argon2id; existing scrypt hashes are verified and upgraded to Argon2id after a successful login. Session tokens are stored as hashes and sent only in HttpOnly, SameSite=Strict cookies. New accounts are not automatically email- or phone-verified. Set `AUTH_COOKIE_SECURE=false` only when testing over local HTTP.

Login accepts a username, email, or User ID. Guest sessions expire after 12 hours and cannot access stored files. Password recovery does not send a reset link because no email/SMS delivery provider is configured; the endpoint returns the same administrator-assisted recovery message regardless of whether an account exists.

Registered users can browse and upload only records explicitly owned by their account. New files uploaded while signed in are associated with that account. Existing Telegram/channel records and legacy administrator uploads have no reliable DarzDrive owner mapping, so they remain visible only through the legacy administrator access rather than being exposed to newly registered users. The existing `ADMIN_PASS` remains a separate privileged path for channel-wide actions. Admin-only pages require an authenticated account whose role has been assigned by an administrator; role assignment is an explicit Turso maintenance action, for example:

```sql
UPDATE users SET role = 'admin' WHERE account_id = '<seven-digit User ID>';
```

Only run this statement for a verified administrator account.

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

Create an account or sign in to access your account-scoped drive. To use the existing channel-wide administrator dashboard and synchronization controls, enter `ADMIN_PASS` with the key button. On first run DarzDrive scans historical messages; subsequent syncs use a Turso-persisted message checkpoint. The dashboard starts a catch-up sync after service startup, making missed updates recoverable after a Render restart. Use the adjacent full-scan control to reconcile history and deleted messages. Sync status includes actionable Telegram/database errors and progress. Existing records from the pre-channel-ID schema are assigned to the configured storage channel at startup and trigger a full Telegram history reconciliation.

Uploads from the web drive are sent to the configured channel and indexed with a random public file ID and a separate Telegram message reference. Registered-user uploads are isolated by their account owner; uploads made with `ADMIN_PASS` remain administrator-managed. Use the folder selector to browse folders; folder paths can also be stored in Telegram message captions with `Folder: /path/to/folder`.

The drive marks indexed files as missing when Telegram reports their channel messages deleted. A full scan can reconcile records deleted while the service was offline. The dashboard provides category navigation, search, folder/date filtering, sort and view modes, favorites, batch selection, and bulk actions. Image previews stream directly from Telegram; video thumbnails use Telegram-provided thumbnails first, with an FFmpeg seek-based thumbnail fallback when installed.

The optional Private Vault encrypts file metadata with AES-GCM before storing it in Turso. Unlock keys are verified server-side and never persisted by the browser; authenticated vault sessions use HttpOnly, SameSite cookies and expire after 12 hours. Configure `VAULT_SECRET` before moving files into the vault, and keep it stable and backed up. Files and thumbnails remain in Telegram/the local thumbnail cache; the vault protects metadata and access through DarzDrive, not Telegram channel administrators or direct Telegram access.

The bot must be able to access the configured channel for history and updates. This environment has no Telegram credentials, so actual bot channel access cannot be confirmed by local tests. If the bot receives a channel-access/history error, grant it channel membership/admin access and verify `CHANNEL_ID`; an authorized user-session fallback would require Telegram API ID/hash, a phone number, one-time login code, and possibly the account's 2FA password, plus secure persistent session storage.

## API

| Endpoint | Method | Purpose |
| --- | --- | --- |
| `/api/files?all_files=true` | `GET` | Account-scoped file listing with a session cookie, or channel-wide listing with `x-auth: <ADMIN_PASS>` |
| `/api/files/by-message/{message_id}` | `GET` | Get an owned file and same-folder siblings; share links use a separate validated share token |
| `/api/auth/register` | `POST` | Create an account and authenticated session with username, email, phone, password and `confirm_password` |
| `/api/auth/login` | `POST` | Create an HttpOnly session using username, email, or seven-digit `identifier` and password |
| `/api/auth/guest` | `POST` | Create a restricted guest session (12-hour expiration) |
| `/api/auth/password-reset` | `POST` | Return the non-enumerating recovery response; no delivery provider is configured |
| `/api/auth/logout` | `POST` | Revoke the current account session |
| `/api/auth/me` | `GET` | Return the current authenticated account |
| `/api/sync` | `POST` | Start incremental sync; `?full_scan=true` reconciles all history; requires `x-auth: <ADMIN_PASS>` |
| `/api/sync/status` | `GET` | Read sync progress; requires `x-auth: <ADMIN_PASS>` |
| `/api/upload` | `POST` | Upload a file for the signed-in user, or use `x-auth: <ADMIN_PASS>` for administrator-managed uploads |
| `/api/files/{file_id}/favorite` | `PATCH` | Persist favorite state; requires `x-auth: <ADMIN_PASS>` |
| `/api/files/bulk-move` | `POST` | Move indexed records to a folder; requires `x-auth: <ADMIN_PASS>` |
| `/api/vault/*` | Various | Encrypted vault APIs; unlock uses a server-set secret and an HttpOnly session cookie |
| `/stream/{message_id}` | `GET`, `HEAD` | Preview/stream owned media with byte-range support; public share links are explicitly token-authorized |
| `/stream/{message_id}/{filename}?dl=1` | `GET`, `HEAD` | Download Telegram media |

File access uses message IDs from the configured channel; no course or batch tokens are used by the frontend.
