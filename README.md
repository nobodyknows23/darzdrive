# DarzDrive

DarzDrive is a personal cloud drive backed by a Telegram storage channel. File bytes stay in Telegram; Turso stores searchable metadata and Telegram message IDs. The web app supports channel-history synchronization, uploads, previews, streaming, and downloads.

## Configuration

Copy `.env.example` to `.env` and set:

- `API_ID`, `API_HASH`, and `BOT_TOKEN` for the connected Kurigram client.
- `CHANNEL_ID` to your storage channel (the bot must be an administrator).
- `ADMIN_PASS` to a strong private password. Admin actions fail closed if it is unset.
- `TURSO_DATABASE_URL` and `TURSO_AUTH_TOKEN` for the existing Turso database.

Do not commit `.env` or send these credentials to clients. On startup, DarzDrive adds the `channel_id`, `caption`, `file_unique_id`, and `telegram_deleted` metadata columns and a unique `(channel_id, message_id)` index. Existing records without a channel ID are not shown in the personal drive; legacy share tokens attached to those rows are invalidated.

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

Open the site, enter `ADMIN_PASS` with the key button, then choose **Sync channel** to import existing Telegram messages. Synchronization scans channel history in pages, records supported media metadata without downloading or re-uploading media, and can be safely repeated. The progress panel reports scanned, imported, skipped, and failed messages.

Uploads from the web drive are sent to the configured channel and indexed by the returned Telegram message ID. Use the folder selector to browse folders; folder paths can also be stored in Telegram message captions with `Folder: /path/to/folder`.

The drive marks indexed files as missing when Telegram reports their channel messages deleted. A full **Sync channel** also reconciles records after downtime. Missing records stay visible with a red indicator until removed. The storage explorer summarizes available files by media category and folder. Repeated Telegram message IDs are already prevented by the database's unique index; files with matching Telegram `file_unique_id` values are additionally labeled as duplicate uploads.

## API

| Endpoint | Method | Purpose |
| --- | --- | --- |
| `/api/files?all_files=true` | `GET` | List channel files with category/folder summaries, duplicate counts, and missing-message status |
| `/api/files/by-message/{message_id}` | `GET` | Get a file and same-folder siblings |
| `/api/sync` | `POST` | Start synchronization; requires `x-auth: <ADMIN_PASS>` |
| `/api/sync/status` | `GET` | Read sync progress; requires `x-auth: <ADMIN_PASS>` |
| `/api/upload` | `POST` | Upload a file; requires `x-auth: <ADMIN_PASS>` |
| `/stream/{message_id}` | `GET`, `HEAD` | Preview/stream Telegram media with byte-range support |
| `/stream/{message_id}/{filename}?dl=1` | `GET`, `HEAD` | Download Telegram media |

File access uses message IDs from the configured channel; no course or batch tokens are used by the frontend.
