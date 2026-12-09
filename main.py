import os
import re
import time
import secrets
import shutil
import tempfile
import mimetypes
import asyncio
import hashlib
import hmac
import json
import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Optional
from contextlib import asynccontextmanager
from fastapi import FastAPI, UploadFile, File, Form, Request, HTTPException, Header, Response
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from pyrogram import Client, filters
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton, Message, LinkPreviewOptions, CallbackQuery
from pyrogram.errors import FloodWait
from dotenv import load_dotenv

load_dotenv()

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from database import (
    backfill_legacy_file_channel,
    connect_db,
    startup_database_error,
    table_columns,
)
from auth import (
    AUTH_COOKIE_SECURE,
    SESSION_DURATION,
    _check_same_origin,
    get_authenticated_user_context,
    hash_session_token,
    router as auth_router,
)
from migrations.migration_manager import apply_migrations

API_ID = int(os.getenv("API_ID", "0"))
API_HASH = os.getenv("API_HASH", "")
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
CHANNEL_ID = int(os.getenv("CHANNEL_ID", "0"))
ADMIN_PASS = os.getenv("ADMIN_PASS", "")
VAULT_SECRET = os.getenv("VAULT_SECRET", "")
VAULT_COOKIE_SECURE = os.getenv("VAULT_COOKIE_SECURE", "true").lower() != "false"
PORT = int(os.getenv("PORT", "3005"))
THUMBNAIL_ACCESS_SECRET = secrets.token_bytes(32)
LEGACY_ADMIN_COOKIE_NAME = "darzdrive_admin_session"
BASE_URL = os.getenv("BASE_URL", "").rstrip("/")
ALLOWED_TELEGRAM_USERS = os.getenv("ALLOWED_TELEGRAM_USERS", "").strip()
allowed_user_list = [u.strip().lower() for u in ALLOWED_TELEGRAM_USERS.split(",") if u.strip()]
if VAULT_SECRET and len(VAULT_SECRET.encode("utf-8")) < 32:
    raise RuntimeError("VAULT_SECRET must be at least 32 bytes when Private Vault is enabled.")
VAULT_KEY = (
    hashlib.scrypt(
        VAULT_SECRET.encode("utf-8"),
        salt=b"darzdrive-private-vault-v1",
        n=2**14,
        r=8,
        p=1,
        dklen=32,
    )
    if VAULT_SECRET
    else None
)
vault_sessions: dict[str, float] = {}
vault_unlock_attempts: dict[str, list[float]] = {}

def is_telegram_user_allowed(user) -> bool:
    if not allowed_user_list:
        return True
    if not user:
        return False
    user_id = str(user.id)
    username = (user.username or "").lower()
    return user_id in allowed_user_list or username in allowed_user_list


def vault_key_check(key: bytes) -> str:
    return hmac.new(key, b"darzdrive-vault-key-check-v1", hashlib.sha256).hexdigest()


def format_size_human(size_bytes: int) -> str:
    if not size_bytes or size_bytes <= 0:
        return "0 B"
    units = ["B", "KB", "MB", "GB", "TB"]
    i = 0
    val = float(size_bytes)
    while val >= 1024 and i < len(units) - 1:
        val /= 1024
        i += 1
    return f"{val:.2f} {units[i]}"


def generate_file_id() -> str:
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    return "".join(secrets.choice(alphabet) for _ in range(20))


def allocate_file_id(cursor) -> str:
    while True:
        file_id = generate_file_id()
        cursor.execute("SELECT 1 FROM files WHERE file_id = ?", (file_id,))
        if cursor.fetchone() is None:
            return file_id


def serialize_file_row(row) -> dict:
    data = dict(row)
    data.pop("owner_user_id", None)
    data.pop("share_token", None)
    public_id = data.pop("file_id", None)
    if not public_id:
        raise RuntimeError("File record is missing its public file ID.")
    data["id"] = public_id
    data["file_id"] = public_id
    return data


def file_category(mime_type: str, file_name: str) -> str:
    mime = (mime_type or "").lower()
    extension = os.path.splitext(file_name or "")[1].lower()
    if mime.startswith("video/"):
        return "Video"
    if mime.startswith("audio/"):
        return "Audio"
    if mime.startswith("image/"):
        return "Image"
    if mime in {"application/pdf"} or extension in {
        ".pdf", ".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx",
        ".txt", ".csv", ".md", ".rtf", ".odt", ".ods",
    }:
        return "Document"
    return "Other"


def folder_from_caption(caption: str) -> str:
    match = re.search(
        r"(?:^|[\n|])\s*(?:folder|path)\s*:\s*`?([^`\n|]+)",
        caption or "",
        flags=re.IGNORECASE,
    )
    if not match:
        return "/"
    parts = [
        part.strip()
        for part in match.group(1).replace("\\", "/").split("/")
        if part.strip() and part.strip() not in {".", ".."}
    ]
    return "/" + "/".join(parts) if parts else "/"


def normalize_folder_path(path: str) -> str:
    if not isinstance(path, str) or len(path) > 500:
        raise HTTPException(status_code=400, detail="Invalid folder path.")
    parts = path.replace("\\", "/").split("/")
    if any(part.strip() in {".", ".."} for part in parts):
        raise HTTPException(status_code=400, detail="Folder path cannot contain dot segments.")
    clean_parts = [part.strip() for part in parts if part.strip()]
    if any(any(ord(character) < 32 for character in part) for part in clean_parts):
        raise HTTPException(status_code=400, detail="Folder path contains invalid characters.")
    return "/" + "/".join(clean_parts) if clean_parts else "/"


def channel_message_file(message: Message) -> dict | None:
    media_types = (
        "document",
        "video",
        "audio",
        "animation",
        "voice",
        "video_note",
        "sticker",
    )
    media = next(
        (getattr(message, media_type, None) for media_type in media_types
         if getattr(message, media_type, None) is not None),
        None,
    )
    media_type = next(
        (name for name in media_types if getattr(message, name, None) is media),
        "",
    )
    photo = getattr(message, "photo", None)
    if media is None and photo:
        media = photo[-1] if isinstance(photo, (list, tuple)) else photo
        media_type = "photo"
    if media is None:
        return None

    message_id = int(message.id)
    caption = getattr(message, "caption", None) or ""
    file_name = getattr(media, "file_name", None)
    if not file_name:
        extension = {
            "video": ".mp4",
            "audio": ".mp3",
            "animation": ".mp4",
            "voice": ".ogg",
            "video_note": ".mp4",
            "photo": ".jpg",
        }.get(media_type, "")
        file_name = f"{media_type or 'file'}_{message_id}{extension}"
    mime_type = getattr(media, "mime_type", None)
    if not mime_type:
        mime_type = mimetypes.guess_type(file_name)[0]
    if not mime_type and media_type == "photo":
        mime_type = "image/jpeg"
    if not mime_type:
        mime_type = "application/octet-stream"

    message_date = getattr(message, "date", None)
    created_at = message_date.isoformat() if message_date else None
    return {
        "message_id": message_id,
        "name": os.path.basename(file_name),
        "size": int(getattr(media, "file_size", 0) or 0),
        "mime_type": mime_type,
        "file_unique_id": getattr(media, "file_unique_id", None),
        "duration": getattr(media, "duration", None),
        "folder": folder_from_caption(caption),
        "caption": caption,
        "created_at": created_at,
    }

def init_db():
    conn = connect_db()
    c = conn.cursor()
    try:
        c.execute("""
            CREATE TABLE IF NOT EXISTS files (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                message_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                size INTEGER NOT NULL,
                mime_type TEXT NOT NULL,
                folder TEXT DEFAULT '/',
                share_token TEXT,
                caption TEXT,
                channel_id INTEGER,
                file_unique_id TEXT,
                telegram_deleted INTEGER NOT NULL DEFAULT 0,
                is_favorite INTEGER NOT NULL DEFAULT 0,
                folder_override INTEGER NOT NULL DEFAULT 0,
                duration REAL,
                file_id TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS folders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                path TEXT UNIQUE NOT NULL,
                share_token TEXT UNIQUE,
                channel_id INTEGER,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        c.execute("INSERT OR IGNORE INTO folders (path) VALUES ('/')")
        apply_migrations(conn)

        # Inspect result metadata instead of issuing a PRAGMA over HTTP.
        file_columns = table_columns(c, "files")
        if "share_token" not in file_columns:
            c.execute("ALTER TABLE files ADD COLUMN share_token TEXT")
        if "caption" not in file_columns:
            c.execute("ALTER TABLE files ADD COLUMN caption TEXT")
        if "channel_id" not in file_columns:
            c.execute("ALTER TABLE files ADD COLUMN channel_id INTEGER")
        if "file_unique_id" not in file_columns:
            c.execute("ALTER TABLE files ADD COLUMN file_unique_id TEXT")
        if "telegram_deleted" not in file_columns:
            c.execute(
                "ALTER TABLE files ADD COLUMN telegram_deleted INTEGER NOT NULL DEFAULT 0"
            )
        if "is_favorite" not in file_columns:
            c.execute("ALTER TABLE files ADD COLUMN is_favorite INTEGER NOT NULL DEFAULT 0")
        if "folder_override" not in file_columns:
            c.execute("ALTER TABLE files ADD COLUMN folder_override INTEGER NOT NULL DEFAULT 0")
        if "duration" not in file_columns:
            c.execute("ALTER TABLE files ADD COLUMN duration REAL")
        if "file_id" not in file_columns:
            c.execute("ALTER TABLE files ADD COLUMN file_id TEXT")
        # Older deployments used a single configured channel before storing its ID per row.
        legacy_channel_rows = backfill_legacy_file_channel(c, CHANNEL_ID)
        c.execute("SELECT id FROM files WHERE file_id IS NULL")
        missing_file_ids = [row["id"] for row in c.fetchall()]
        c.execute("SELECT file_id FROM files WHERE file_id IS NOT NULL")
        known_file_ids = {row["file_id"] for row in c.fetchall()}
        for internal_id in missing_file_ids:
            public_id = generate_file_id()
            while public_id in known_file_ids:
                public_id = generate_file_id()
            c.execute(
                "UPDATE files SET file_id = ? WHERE id = ?",
                (public_id, internal_id),
            )
            known_file_ids.add(public_id)
        c.execute("UPDATE files SET share_token = NULL WHERE channel_id IS NULL")

        folder_columns = table_columns(c, "folders")
        if "share_token" not in folder_columns:
            c.execute("ALTER TABLE folders ADD COLUMN share_token TEXT")
        if "channel_id" not in folder_columns:
            c.execute("ALTER TABLE folders ADD COLUMN channel_id INTEGER")
        if CHANNEL_ID:
            c.execute(
                "UPDATE folders SET channel_id = ? WHERE channel_id IS NULL",
                (CHANNEL_ID,),
            )
        c.execute("UPDATE folders SET share_token = NULL WHERE channel_id IS NULL")

        if "user_id" not in file_columns:
            c.execute("ALTER TABLE files ADD COLUMN user_id INTEGER")
        if "user_id" not in folder_columns:
            c.execute("ALTER TABLE folders ADD COLUMN user_id INTEGER")

        c.execute("""
            CREATE TABLE IF NOT EXISTS bot_users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                first_name TEXT,
                base_folder TEXT NOT NULL,
                active_folder TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS channel_sync_state (
                channel_id INTEGER PRIMARY KEY,
                last_message_id INTEGER NOT NULL DEFAULT 0,
                last_success_at TIMESTAMP,
                last_error TEXT
            )
        """)
        if legacy_channel_rows:
            # Re-scan Telegram so stale legacy references are reconciled against channel history.
            c.execute(
                "UPDATE channel_sync_state SET last_success_at = NULL "
                "WHERE channel_id = ?",
                (CHANNEL_ID,),
            )
        c.execute("""
            CREATE TABLE IF NOT EXISTS vault_items (
                vault_id TEXT PRIMARY KEY,
                channel_id INTEGER NOT NULL,
                message_ref TEXT NOT NULL,
                encrypted_metadata BLOB NOT NULL,
                UNIQUE (channel_id, message_ref)
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS vault_config (
                channel_id INTEGER PRIMARY KEY,
                key_check TEXT NOT NULL
            )
        """)
        c.execute(
            "SELECT key_check FROM vault_config WHERE channel_id = ?",
            (CHANNEL_ID,),
        )
        vault_config = c.fetchone()
        c.execute("SELECT COUNT(*) FROM vault_items WHERE channel_id = ?", (CHANNEL_ID,))
        vault_item_count = int(c.fetchone()[0])
        if vault_config:
            if VAULT_KEY is None or not secrets.compare_digest(
                vault_config["key_check"], vault_key_check(VAULT_KEY)
            ):
                raise RuntimeError(
                    "VAULT_SECRET is missing or does not match the key used for existing vault data."
                )
        elif vault_item_count:
            if VAULT_KEY is None:
                raise RuntimeError(
                    "VAULT_SECRET is required to preserve existing Private Vault data."
                )
            c.execute(
                "SELECT encrypted_metadata FROM vault_items WHERE channel_id = ?",
                (CHANNEL_ID,),
            )
            try:
                for (encrypted_metadata,) in c.fetchall():
                    nonce, ciphertext = bytes(encrypted_metadata)[:12], bytes(encrypted_metadata)[12:]
                    AESGCM(VAULT_KEY).decrypt(
                        nonce, ciphertext, str(CHANNEL_ID).encode("ascii")
                    )
            except Exception:
                raise RuntimeError(
                    "VAULT_SECRET cannot decrypt existing vault data; refusing to start."
                ) from None
            c.execute(
                "INSERT INTO vault_config (channel_id, key_check) VALUES (?, ?)",
                (CHANNEL_ID, vault_key_check(VAULT_KEY)),
            )
        c.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_files_public_id "
            "ON files (file_id)"
        )
        c.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_files_channel_message "
            "ON files (channel_id, message_id)"
        )
        c.execute(
            "CREATE INDEX IF NOT EXISTS idx_files_channel_fingerprint "
            "ON files (channel_id, file_unique_id, telegram_deleted)"
        )
        c.execute(
            "CREATE INDEX IF NOT EXISTS idx_files_channel_created "
            "ON files (channel_id, created_at DESC)"
        )
        c.execute(
            "CREATE INDEX IF NOT EXISTS idx_files_channel_folder "
            "ON files (channel_id, folder)"
        )
        c.execute(
            "CREATE INDEX IF NOT EXISTS idx_files_channel_favorite "
            "ON files (channel_id, is_favorite, created_at DESC)"
        )

        c.execute(
            "SELECT DISTINCT folder FROM files "
            "WHERE folder IS NOT NULL AND channel_id = ?",
            (CHANNEL_ID,),
        )
        for (fld,) in c.fetchall():
            if fld:
                c.execute(
                    """
                    INSERT INTO folders (path, channel_id)
                    VALUES (?, ?)
                    ON CONFLICT(path) DO UPDATE
                    SET channel_id = excluded.channel_id
                    """,
                    (fld, CHANNEL_ID),
                )

        conn.commit()
    except Exception as exc:
        try:
            conn.rollback()
        except Exception as rollback_error:
            raise startup_database_error(exc, rollback_error) from None
        raise startup_database_error(exc) from None
    finally:
        conn.close()

init_db()

def get_folder_share_token(path: str, user_id: int | None = None) -> str:
    path = path.rstrip("/") or "/"
    conn = connect_db()
    c = conn.cursor()
    c.execute("SELECT share_token FROM folders WHERE path = ?", (path,))
    row = c.fetchone()
    if row and row[0]:
        token = row[0]
        c.execute(
            "UPDATE folders SET channel_id = ? WHERE path = ?",
            (CHANNEL_ID, path),
        )
        if user_id:
            c.execute("UPDATE folders SET user_id = ? WHERE path = ? AND user_id IS NULL", (user_id, path))
        conn.commit()
    else:
        token = secrets.token_urlsafe(14)
        c.execute(
            """
            INSERT INTO folders (path, share_token, user_id, channel_id)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(path) DO UPDATE SET
                share_token = excluded.share_token,
                channel_id = excluded.channel_id
            """,
            (path, token, user_id, CHANNEL_ID),
        )
        conn.commit()
    conn.close()
    return token

# ========================================================
# Boosted Telegram MTProto Upload Engine
# ========================================================
import math
import io
from hashlib import md5
import functools
from pyrogram import raw, StopTransmission

async def boosted_save_file(
    self: Client,
    path,
    file_id: int | None = None,
    file_part: int = 0,
    progress=None,
    progress_args: tuple = (),
):
    async with self.save_file_semaphore:
        if path is None:
            return None

        failures: list[Exception] = []

        async def worker(session):
            while True:
                data = await queue.get()
                if data is None:
                    return
                try:
                    await session.invoke(data)
                except Exception as e:
                    failures.append(e)

        part_size = 512 * 1024

        if isinstance(path, (str, os.PathLike)):
            fp = open(path, "rb")
        elif isinstance(path, io.IOBase):
            fp = path
        else:
            raise ValueError("Invalid file. Expected file path or binary pointer")

        file_name = getattr(fp, "name", "file.bin")
        fp.seek(0, os.SEEK_END)
        file_size = fp.tell()
        fp.seek(0)

        if file_size == 0:
            raise ValueError("File size equals to 0 B")

        file_size_limit_mib = 4000 if (self.me and self.me.is_premium) else 2000
        if file_size > file_size_limit_mib * 1024 * 1024:
            raise ValueError(f"Can't upload files bigger than {file_size_limit_mib} MiB")

        file_total_parts = int(math.ceil(file_size / part_size))
        is_big = file_size > 10 * 1024 * 1024
        
        # High-throughput workers: 8 parallel workers for big files, 4 for small files
        workers_count = min(8, file_total_parts) if is_big else min(4, file_total_parts)
        is_missing_part = file_id is not None
        file_id = file_id or self.rnd_id()
        md5_sum = md5() if not is_big and not is_missing_part else None
        dc_id = await self.storage.dc_id()

        session = await self.get_session(dc_id, is_media=True)

        # Buffer queue to keep all workers saturated
        queue = asyncio.Queue(maxsize=workers_count * 2)
        workers = [asyncio.create_task(worker(session)) for _ in range(workers_count)]

        try:
            fp.seek(part_size * file_part)

            while True:
                chunk = fp.read(part_size)
                if not chunk:
                    if not is_big and not is_missing_part:
                        md5_sum = "".join([hex(i)[2:].zfill(2) for i in md5_sum.digest()])
                    break

                if is_big:
                    rpc = raw.functions.upload.SaveBigFilePart(
                        file_id=file_id,
                        file_part=file_part,
                        file_total_parts=file_total_parts,
                        bytes=chunk,
                    )
                else:
                    rpc = raw.functions.upload.SaveFilePart(
                        file_id=file_id, file_part=file_part, bytes=chunk
                    )

                await queue.put(rpc)

                if is_missing_part:
                    break

                if not is_big and not is_missing_part:
                    md5_sum.update(chunk)

                file_part += 1

                if progress:
                    func = functools.partial(
                        progress,
                        min(file_part * part_size, file_size),
                        file_size,
                        *progress_args,
                    )
                    if asyncio.iscoroutinefunction(progress):
                        await func()
                    else:
                        await asyncio.get_running_loop().run_in_executor(self.executor, func)
        except StopTransmission:
            raise
        except Exception as e:
            raise
        finally:
            for _ in workers:
                await queue.put(None)
            await asyncio.gather(*workers)
            if isinstance(path, (str, os.PathLike)):
                fp.close()

        if failures:
            raise failures[0]

        if is_missing_part:
            return None

        if is_big:
            return raw.types.InputFileBig(id=file_id, parts=file_total_parts, name=file_name)

        return raw.types.InputFile(
            id=file_id, parts=file_total_parts, name=file_name, md5_checksum=md5_sum
        )

Client.save_file = boosted_save_file

bot = Client(
    "tg_drive_bot",
    api_id=API_ID,
    api_hash=API_HASH,
    bot_token=BOT_TOKEN,
    in_memory=True,
    max_concurrent_transmissions=10
)


@bot.on_deleted_messages()
async def mark_deleted_channel_files(_client: Client, messages: list[Message]):
    deleted_messages = [
        (CHANNEL_ID, int(message.id))
        for message in messages
        if getattr(getattr(message, "chat", None), "id", None) == CHANNEL_ID
    ]
    if not deleted_messages:
        return

    conn = None
    try:
        conn = connect_db()
        conn.cursor().executemany(
            "UPDATE files SET telegram_deleted = 1 "
            "WHERE channel_id = ? AND message_id = ?",
            deleted_messages,
        )
        if VAULT_KEY is not None:
            cursor = conn.cursor()
            for channel_id, message_id in deleted_messages:
                cursor.execute(
                    "SELECT vault_id, encrypted_metadata FROM vault_items "
                    "WHERE channel_id = ? AND message_ref = ?",
                    (channel_id, vault_message_ref(message_id)),
                )
                row = cursor.fetchone()
                if row:
                    metadata = decrypt_vault_metadata(row["encrypted_metadata"])
                    metadata["telegram_deleted"] = True
                    cursor.execute(
                        "UPDATE vault_items SET encrypted_metadata = ? WHERE vault_id = ?",
                        (encrypt_vault_metadata(metadata), row["vault_id"]),
                    )
        conn.commit()
    except Exception as exc:
        print(f"[channel_sync] Deleted-message update failed: {sync_error_detail(exc)}")
        record_channel_update_error(exc)
    finally:
        if conn:
            conn.close()


def get_chunk_base_dir():
    # Prefer /dev/shm (RAM disk) for zero-latency I/O if available with at least 2GB free
    shm = "/dev/shm"
    if os.path.exists(shm) and os.access(shm, os.W_OK):
        try:
            stat = os.statvfs(shm)
            free_bytes = stat.f_bavail * stat.f_frsize
            if free_bytes > 2 * 1024 * 1024 * 1024:
                p = os.path.join(shm, "tg_chunks")
                os.makedirs(p, exist_ok=True)
                return p
        except Exception:
            pass
    p = os.path.join(tempfile.gettempdir(), "tg_chunks")
    os.makedirs(p, exist_ok=True)
    return p

chunk_locks: dict[str, asyncio.Lock] = {}
completed_chunk_uploads: dict[str, dict] = {}

def get_chunk_lock(upload_id: str) -> asyncio.Lock:
    if upload_id not in chunk_locks:
        chunk_locks[upload_id] = asyncio.Lock()
    return chunk_locks[upload_id]

async def cleanup_stale_chunks():
    while True:
        try:
            await asyncio.sleep(1800)
            base = get_chunk_base_dir()
            if os.path.exists(base):
                now = time.time()
                for entry in os.scandir(base):
                    if entry.is_dir():
                        try:
                            if now - entry.stat().st_mtime > 7200:
                                shutil.rmtree(entry.path, ignore_errors=True)
                        except Exception:
                            pass
        except asyncio.CancelledError:
            break
        except Exception as e:
            print(f"Cleanup error: {e}")

media_processing_queue: asyncio.Queue = asyncio.Queue()

async def media_queue_worker():
    while True:
        try:
            job = await media_processing_queue.get()
            try:
                if job.get("mode") == "batch":
                    await process_batch_job(job)
                else:
                    await process_single_job(job)
            except Exception as e:
                print(f"[media_queue_worker job error] {e}")
            finally:
                media_processing_queue.task_done()
        except asyncio.CancelledError:
            break
        except Exception as e:
            print(f"[media_queue_worker loop error] {e}")
            await asyncio.sleep(1)

@asynccontextmanager
async def lifespan(app: FastAPI):
    await bot.start()
    print("Telegram MTProto client connected.")
    cleanup_task = asyncio.create_task(cleanup_stale_chunks())
    worker_task = asyncio.create_task(media_queue_worker())
    sync_task = (
        asyncio.create_task(synchronize_channel_history())
        if CHANNEL_ID
        else None
    )
    try:
        yield
    finally:
        tasks = [cleanup_task, worker_task]
        if sync_task:
            tasks.append(sync_task)
        for task in tasks:
            task.cancel()
        await asyncio.gather(
            *tasks, return_exceptions=True
        )
        await bot.stop()

app = FastAPI(lifespan=lifespan)
app.include_router(auth_router)


@app.post("/api/auth/admin-session")
async def create_legacy_admin_session(request: Request, x_auth: str = Header("")):
    _check_same_origin(request)
    verify_auth(x_auth)
    token = secrets.token_urlsafe(32)
    expires_at = (datetime.now(timezone.utc) + SESSION_DURATION).strftime(
        "%Y-%m-%d %H:%M:%S"
    )
    conn = connect_db()
    try:
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO legacy_admin_sessions (token_hash, expires_at) VALUES (?, ?)",
            (hash_session_token(token), expires_at),
        )
        conn.commit()
    finally:
        conn.close()
    response = JSONResponse(
        {"status": "authenticated"},
        headers={"Cache-Control": "no-store"},
    )
    response.set_cookie(
        LEGACY_ADMIN_COOKIE_NAME,
        token,
        max_age=int(SESSION_DURATION.total_seconds()),
        httponly=True,
        secure=AUTH_COOKIE_SECURE,
        samesite="strict",
        path="/",
    )
    return response


@app.post("/api/auth/admin-session/logout")
async def revoke_legacy_admin_session(request: Request):
    _check_same_origin(request)
    token = request.cookies.get(LEGACY_ADMIN_COOKIE_NAME)
    if token:
        conn = connect_db()
        try:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE legacy_admin_sessions SET revoked_at = CURRENT_TIMESTAMP "
                "WHERE token_hash = ? AND revoked_at IS NULL",
                (hash_session_token(token),),
            )
            conn.commit()
        finally:
            conn.close()
    response = JSONResponse(
        {"status": "logged_out"},
        headers={"Cache-Control": "no-store"},
    )
    response.delete_cookie(
        LEGACY_ADMIN_COOKIE_NAME,
        httponly=True,
        secure=AUTH_COOKIE_SECURE,
        samesite="strict",
        path="/",
    )
    return response

# Mount Vite React frontend static assets if available
DIST_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dist")
if os.path.exists(DIST_DIR):
    assets_dir = os.path.join(DIST_DIR, "assets")
    if os.path.exists(assets_dir):
        app.mount("/assets", StaticFiles(directory=assets_dir), name="assets")

# ========================================================
# Video / Image Thumbnail Generation & Cache
# ========================================================

THUMB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cache", "thumbnails")
os.makedirs(THUMB_DIR, exist_ok=True)
_thumb_locks: dict[int, asyncio.Lock] = {}

async def get_or_create_thumbnail(message_id: int) -> Optional[str]:
    thumb_path = os.path.join(THUMB_DIR, f"{message_id}.jpg")
    if os.path.exists(thumb_path) and os.path.getsize(thumb_path) > 0:
        return thumb_path

    if message_id not in _thumb_locks:
        _thumb_locks[message_id] = asyncio.Lock()

    async with _thumb_locks[message_id]:
        if os.path.exists(thumb_path) and os.path.getsize(thumb_path) > 0:
            return thumb_path

        # 1. Try Telegram native media thumbnail
        try:
            msg = await bot.get_messages(CHANNEL_ID, message_id)
            if msg and msg.media:
                media = getattr(msg, msg.media.value)
                thumbs = getattr(media, "thumbs", None)
                if not thumbs and getattr(msg, "photo", None):
                    thumbs = [msg.photo[-1] if isinstance(msg.photo, list) else msg.photo]

                if thumbs:
                    best_thumb = thumbs[-1]
                    data = await bot.download_media(best_thumb.file_id, in_memory=True)
                    if data and hasattr(data, "getvalue") and len(data.getvalue()) > 0:
                        tmp_path = f"{thumb_path}.tmp.{os.getpid()}"
                        with open(tmp_path, "wb") as f:
                            f.write(data.getvalue())
                        os.replace(tmp_path, thumb_path)
                        return thumb_path
        except Exception as e:
            print(f"[Thumbnail Telegram error] {message_id}: {e}")

        # 2. Try FFmpeg extraction fallback if video
        if shutil.which("ffmpeg"):
            try:
                expires = int(time.time()) + 30
                signature = hmac.new(
                    THUMBNAIL_ACCESS_SECRET,
                    f"{message_id}:{expires}".encode("ascii"),
                    hashlib.sha256,
                ).hexdigest()
                stream_url = (
                    f"http://127.0.0.1:{PORT}/stream/{message_id}"
                    f"?thumbnail_expires={expires}&thumbnail_signature={signature}"
                )
                tmp_path = f"{thumb_path}.tmp.{os.getpid()}.jpg"
                cmd = [
                    "ffmpeg", "-y", "-ss", "00:00:02",
                    "-i", stream_url,
                    "-vframes", "1",
                    "-q:v", "3",
                    tmp_path
                ]
                proc = await asyncio.create_subprocess_exec(
                    *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
                )
                await asyncio.wait_for(proc.communicate(), timeout=12)
                if os.path.exists(tmp_path) and os.path.getsize(tmp_path) > 0:
                    os.replace(tmp_path, thumb_path)
                    return thumb_path
            except Exception as e:
                print(f"[Thumbnail FFmpeg error] {message_id}: {e}")

    return None

@app.api_route("/thumb/{message_id}", methods=["GET", "HEAD"])
async def serve_file_thumbnail(
    message_id: int, request: Request, x_auth: str = Header("")
):
    conn = connect_db()
    c = conn.cursor()
    c.execute(
        "SELECT id, message_id, owner_user_id, share_token FROM files "
        "WHERE message_id = ? AND channel_id = ? "
        "AND telegram_deleted = 0",
        (message_id, CHANNEL_ID),
    )
    result = c.fetchone()
    row = dict(result) if result else None
    conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="File not found")
    row["_private"] = authorize_file_access(
        request, row, x_auth, request.query_params.get("share_token")
    )

    thumb_path = await get_or_create_thumbnail(message_id)
    if not thumb_path or not os.path.exists(thumb_path):
        raise HTTPException(status_code=404, detail="Thumbnail not available")

    return FileResponse(
        thumb_path,
        media_type="image/jpeg",
        headers={"Cache-Control": "private, no-store"}
    )

@app.api_route("/thumb/f/{token}", methods=["GET", "HEAD"])
async def serve_file_thumbnail_by_token(token: str):
    conn = connect_db()
    c = conn.cursor()
    c.execute(
        "SELECT message_id FROM files WHERE share_token = ? AND channel_id = ?",
        (token, CHANNEL_ID),
    )
    row = c.fetchone()
    conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="File not found")

    message_id = row[0]
    thumb_path = await get_or_create_thumbnail(message_id)
    if not thumb_path or not os.path.exists(thumb_path):
        raise HTTPException(status_code=404, detail="Thumbnail not available")

    return FileResponse(
        thumb_path,
        media_type="image/jpeg",
        headers={"Cache-Control": "public, max-age=604800, immutable"}
    )

# ========================================================
# Telegram Bot Interactive PM Handlers & User Isolation
# ========================================================

def get_link_preview_opts(disable_preview: bool = True):
    try:
        return LinkPreviewOptions(is_disabled=disable_preview)
    except Exception:
        return None

async def reply_text_safe(message: Message, text: str, reply_markup=None, disable_preview: bool = True):
    opts = get_link_preview_opts(disable_preview)
    for attempt in range(4):
        try:
            if opts is not None:
                try:
                    return await message.reply_text(text, reply_markup=reply_markup, link_preview_options=opts)
                except TypeError:
                    pass
            return await message.reply_text(text, reply_markup=reply_markup)
        except FloodWait as e:
            wait_s = int(getattr(e, 'value', 3) or 3)
            print(f"[FloodWait on reply] Waiting {wait_s}s...")
            await asyncio.sleep(wait_s + 1)
        except Exception:
            return None
    return None

async def edit_text_safe(message: Message, text: str, reply_markup=None, disable_preview: bool = True):
    if not message:
        return None
    opts = get_link_preview_opts(disable_preview)
    for attempt in range(4):
        try:
            if opts is not None:
                try:
                    return await message.edit_text(text, reply_markup=reply_markup, link_preview_options=opts)
                except TypeError:
                    pass
            return await message.edit_text(text, reply_markup=reply_markup)
        except FloodWait as e:
            wait_s = int(getattr(e, 'value', 3) or 3)
            print(f"[FloodWait on edit] Waiting {wait_s}s...")
            await asyncio.sleep(wait_s + 1)
        except Exception:
            return None
    return None

def get_or_create_bot_user(user) -> dict:
    if not user:
        return {"user_id": 0, "username": "", "first_name": "Anonymous", "base_folder": "/Telegram", "active_folder": "/Telegram"}
    
    user_id = user.id
    username = getattr(user, "username", "") or ""
    first_name = getattr(user, "first_name", "") or ""

    conn = connect_db()
    c = conn.cursor()
    c.execute("SELECT * FROM bot_users WHERE user_id = ?", (user_id,))
    row = c.fetchone()
    if row:
        data = dict(row)
        if data.get("username") != username or data.get("first_name") != first_name:
            c.execute(
                "UPDATE bot_users SET username = ?, first_name = ?, updated_at = CURRENT_TIMESTAMP WHERE user_id = ?",
                (username, first_name, user_id)
            )
            conn.commit()
            data["username"] = username
            data["first_name"] = first_name
        conn.close()
        return data

    # Create new isolated base folder for this user
    if username:
        clean_u = re.sub(r'[^a-zA-Z0-9_]', '', username)
        base_folder = f"/@{clean_u}" if clean_u else f"/user_{user_id}"
    else:
        clean_fn = re.sub(r'[^a-zA-Z0-9_]', '', first_name)
        base_folder = f"/user_{clean_fn}_{user_id}" if clean_fn else f"/user_{user_id}"

    # Check collision with other users
    c.execute("SELECT user_id FROM bot_users WHERE base_folder = ?", (base_folder,))
    if c.fetchone():
        base_folder = f"{base_folder}_{user_id}"

    active_folder = base_folder
    c.execute(
        "INSERT INTO bot_users (user_id, username, first_name, base_folder, active_folder) VALUES (?, ?, ?, ?, ?)",
        (user_id, username, first_name, base_folder, active_folder)
    )
    conn.commit()
    conn.close()

    # Ensure base folder is in folders table with a share token
    get_folder_share_token(base_folder, user_id)

    return {
        "user_id": user_id,
        "username": username,
        "first_name": first_name,
        "base_folder": base_folder,
        "active_folder": active_folder
    }

def set_user_active_folder(user_id: int, folder_path: str):
    conn = connect_db()
    c = conn.cursor()
    c.execute("UPDATE bot_users SET active_folder = ?, updated_at = CURRENT_TIMESTAMP WHERE user_id = ?", (folder_path, user_id))
    conn.commit()
    conn.close()

def get_relative_folder_name(full_path: str, base_folder: str) -> str:
    if not full_path or full_path == base_folder or full_path == "/":
        return "🏠 Root"
    if full_path.startswith(base_folder + "/"):
        rel = full_path[len(base_folder):]
        return rel if rel.startswith("/") else f"/{rel}"
    return full_path

def resolve_user_folder_path(user_base: str, input_path: str) -> str:
    clean = (input_path or "").strip()
    if not clean or clean.lower() in ("/", "root", "home", "/root", "/home"):
        return user_base
    if clean.startswith(user_base + "/") or clean == user_base:
        return clean
    sub = clean.lstrip("/").rstrip("/")
    parts = [p.strip() for p in sub.split("/") if p.strip()]
    if not parts:
        return user_base
    return f"{user_base}/{'/'.join(parts)}"

def parse_folder_command(text: str) -> str | None:
    if not text:
        return None
    clean = text.strip()
    if clean.lower().startswith("/folder"):
        parts = clean.split(maxsplit=1)
        if len(parts) > 1 and parts[1].strip():
            f = parts[1].strip()
            if not f.startswith("/"):
                f = "/" + f
            return f.rstrip("/") or "/"
        return None

    if clean.startswith("/") and not clean.startswith("//"):
        cmd = clean.split()[0]
        # Ignore reserved system commands
        if cmd.lower() in (
            "/start", "/help", "/id", "/myid", "/folders", "/myfolders", "/list",
            "/newfolder", "/mkdir", "/create", "/share", "/sharefolder",
            "/root", "/home", "/resetfolder", "/files", "/status",
            "/delfolder", "/deletefolder", "/rmdir",
            "/clone", "/clonechannel", "/stopclone", "/cancelclone"
        ):
            return None
        f = cmd.rstrip("/")
        return f if f else "/"
    return None

async def perform_delete_folder(folder_path: str, user_id: int | None = None) -> tuple[bool, str, int]:
    folder_path = folder_path.rstrip("/") or "/"
    if folder_path == "/":
        return False, "Cannot delete root directory", 0

    conn = connect_db()
    c = conn.cursor()

    # If user_id is provided, enforce security check
    if user_id:
        c.execute("SELECT base_folder FROM bot_users WHERE user_id = ?", (user_id,))
        urow = c.fetchone()
        if not urow:
            conn.close()
            return False, "User not found", 0
        user_base = urow[0]
        if folder_path == user_base:
            conn.close()
            return False, "Aap apna main root folder delete nahi kar sakte!", 0
        if not folder_path.startswith(user_base + "/"):
            conn.close()
            return False, "Aap sirf apna folder hi delete kar sakte hain!", 0

    c.execute(
        "SELECT id, message_id FROM files WHERE channel_id = ? AND "
        "(folder = ? OR folder LIKE ?)",
        (CHANNEL_ID, folder_path, folder_path + "/%"),
    )
    files_to_del = c.fetchall()
    for fid, mid in files_to_del:
        try:
            await bot.delete_messages(CHANNEL_ID, mid)
        except Exception:
            pass
        c.execute(
            "DELETE FROM files WHERE id = ? AND channel_id = ?",
            (fid, CHANNEL_ID),
        )

    c.execute(
        "DELETE FROM folders WHERE channel_id = ? AND (path = ? OR path LIKE ?)",
        (CHANNEL_ID, folder_path, folder_path + "/%"),
    )
    c.execute("UPDATE bot_users SET active_folder = base_folder WHERE active_folder = ? OR active_folder LIKE ?", (folder_path, folder_path + "/%"))
    conn.commit()
    conn.close()
    return True, "Success", len(files_to_del)

async def build_folders_view(u: dict):
    conn = connect_db()
    c = conn.cursor()
    c.execute("""
        SELECT id, path, share_token FROM folders 
        WHERE channel_id = ? AND (path = ? OR path LIKE ?)
        ORDER BY CASE WHEN path = ? THEN 0 ELSE 1 END, path ASC
    """, (CHANNEL_ID, u["base_folder"], f"{u['base_folder']}/%", u["base_folder"]))
    user_folders = c.fetchall()

    c.execute("""
        SELECT folder, COUNT(*), COALESCE(SUM(size), 0) FROM files 
        WHERE channel_id = ? AND (folder = ? OR folder LIKE ?)
        GROUP BY folder
    """, (CHANNEL_ID, u["base_folder"], f"{u['base_folder']}/%"))
    counts_map = {r[0]: (r[1], r[2]) for r in c.fetchall()}
    conn.close()

    rel_active = get_relative_folder_name(u["active_folder"], u["base_folder"])
    msg_lines = [
        "📂 **Aapka Personal TG-Drive Space** 🚀\n",
        f"👤 **User Space:** `{u['base_folder']}`",
        f"🎯 **Active Target:** `{rel_active}`\n",
        "────────────────────────"
    ]

    buttons = []
    for fid, fpath, ftoken in user_folders:
        rel_name = get_relative_folder_name(fpath, u["base_folder"])
        cnt, sz = counts_map.get(fpath, (0, 0))
        is_active = (fpath == u["active_folder"])
        active_badge = " `[Active ✅]`" if is_active else ""
        fshare = f"{BASE_URL}/share/{ftoken}"
        
        icon = "🏠" if rel_name == "🏠 Root" else "📁"
        msg_lines.append(f"\n{icon} **{rel_name}**{active_badge}")
        msg_lines.append(f"   📊 {cnt} files • {format_size_human(sz)}")
        msg_lines.append(f"   🔗 [Open / Share Link]({fshare})")

        if rel_name != "🏠 Root":
            if not is_active:
                btn_switch = InlineKeyboardButton(f"📂 Switch {rel_name}", callback_data=f"cb:sw:{fid}")
                btn_share = InlineKeyboardButton("🔗 Share", callback_data=f"cb:sh:{fid}")
                btn_del = InlineKeyboardButton("🗑️", callback_data=f"cb:del_ask:{fid}")
                buttons.append([btn_switch, btn_share, btn_del])
            else:
                btn_share = InlineKeyboardButton("🔗 Share Active", callback_data=f"cb:sh:{fid}")
                btn_del = InlineKeyboardButton(f"🗑️ Delete {rel_name}", callback_data=f"cb:del_ask:{fid}")
                buttons.append([btn_share, btn_del])

    buttons.append([
        InlineKeyboardButton("🏠 Switch to Root", callback_data="cb:root"),
        InlineKeyboardButton("🔗 Share Active", callback_data="cb:share_active")
    ])

    msg_lines.append("\n────────────────────────")
    msg_lines.append("💡 *Naya folder banane ke liye `/newfolder <name>` likhein.*")
    msg_lines.append("💡 *Folder delete karne ke liye `/delfolder <name>` likhein.*")
    msg_lines.append("💡 *Fast switch ke liye bas command bhejein (jaise `/movies`).*")

    return "\n".join(msg_lines), InlineKeyboardMarkup(buttons[:10])

def generate_progress_bar(percent: int, length: int = 10) -> str:
    filled = int(round(length * percent / 100))
    filled = max(0, min(length, filled))
    return "█" * filled + "░" * (length - filled)

# ========================================================
# Telegram Channel Cloning Engine
# ========================================================

def parse_link_or_chat(token: str):
    token = token.strip()
    m_priv = re.match(r'https?://t\.me/c/(\d+)(?:/(\d+))?', token)
    if m_priv:
        chat_id = int('-100' + m_priv.group(1))
        msg_id = int(m_priv.group(2)) if m_priv.group(2) else None
        return chat_id, msg_id

    m_pub = re.match(r'https?://t\.me/([a-zA-Z0-9_]+)(?:/(\d+))?', token)
    if m_pub and m_pub.group(1).lower() not in ('c', 'joinchat'):
        chat_id = m_pub.group(1)
        msg_id = int(m_pub.group(2)) if m_pub.group(2) else None
        return chat_id, msg_id

    if token.startswith('@'):
        return token[1:], None

    if re.match(r'^-?\d+$', token):
        return int(token), None

    return None, None

def parse_clone_args(text: str, reply_msg: Optional[Message] = None):
    tokens = [t.strip() for t in text.split()[1:] if t.strip()]
    source_chat = None
    start_id = 1
    end_id = None
    target_val = None

    if reply_msg and getattr(reply_msg, 'forward_from_chat', None):
        source_chat = reply_msg.forward_from_chat.id or reply_msg.forward_from_chat.username
        start_id = reply_msg.forward_from_message_id or 1
        if tokens:
            target_val = tokens[0]
            if len(tokens) > 1 and tokens[1].isdigit():
                end_id = start_id + int(tokens[1]) - 1
        return source_chat, target_val, start_id, end_id

    if not tokens:
        return None, None, None, None

    # Token 0 is source
    s_chat, s_id = parse_link_or_chat(tokens[0])
    if s_chat:
        source_chat = s_chat
        if s_id:
            start_id = s_id

    if not source_chat:
        return None, None, None, None

    idx = 1
    # Check if Token 1 is second link (for range)
    if idx < len(tokens):
        c2, id2 = parse_link_or_chat(tokens[idx])
        if c2 == source_chat and id2:
            end_id = id2
            idx += 1
        elif id2 and not c2:
            end_id = id2
            idx += 1

    # Next token is target
    if idx < len(tokens):
        target_val = tokens[idx]
        idx += 1

    # Optional start/end numbers
    if idx < len(tokens) and tokens[idx].isdigit():
        num = int(tokens[idx])
        idx += 1
        if idx < len(tokens) and tokens[idx].isdigit():
            start_id = num
            end_id = int(tokens[idx])
        else:
            end_id = num

    return source_chat, target_val, start_id, end_id

class CloneSession:
    def __init__(self, user_id: int, source_chat, target_mode: str, target_val, start_id: int, end_id: Optional[int]):
        self.user_id = user_id
        self.source_chat = source_chat
        self.target_mode = target_mode
        self.target_val = target_val
        self.start_id = start_id
        self.end_id = end_id
        self.is_running = True
        self.total_processed = 0
        self.copied_count = 0
        self.skipped_count = 0
        self.failed_count = 0
        self.status_msg: Optional[Message] = None
        self.task: Optional[asyncio.Task] = None

active_clones: dict[int, CloneSession] = {}

async def probe_channel_chunk(chat_id, p: int):
    chunk = list(range(max(1, p - 19), p + 1))
    try:
        msgs = await bot.get_messages(chat_id, chunk)
        valid = [m.id for m in msgs if m and not m.empty]
        return p, valid
    except Exception:
        return p, []

async def fast_detect_range(chat_id) -> tuple[int, int]:
    try:
        chat = await bot.get_chat(chat_id)
        hint = chat.pinned_message.id if chat.pinned_message else 1
    except Exception:
        hint = 1

    checkpoints = [100000, 50000, 25000, 10000, 5000, 3000, 2000, 1000, 500, 200, 100]
    if hint > 1:
        checkpoints.append(hint)
    checkpoints = sorted(list(set(checkpoints)), reverse=True)

    tasks = [probe_channel_chunk(chat_id, cp) for cp in checkpoints]
    results = await asyncio.gather(*tasks)

    valid_points = [p for p, val in results if val]
    if not valid_points:
        try:
            init_msgs = await bot.get_messages(chat_id, list(range(1, 51)))
            init_val = [m.id for m in init_msgs if m and not m.empty]
            if init_val:
                return min(init_val), max(init_val)
        except Exception:
            pass
        return 1, hint or 1

    max_p = max(valid_points)
    min_p = min(valid_points)

    # Binary search for exact max
    low = max_p
    high = max_p + 3500
    exact_max = max_p
    while low <= high:
        mid = (low + high) // 2
        chunk = list(range(mid, min(mid + 15, high + 1)))
        try:
            msgs = await bot.get_messages(chat_id, chunk)
            val = [m.id for m in msgs if m and not m.empty]
            if val:
                exact_max = max(exact_max, max(val))
                low = max(val) + 1
            else:
                high = mid - 1
        except Exception:
            high = mid - 1

    # Binary search for exact min
    low = 1
    high = min_p
    exact_min = min_p
    while low <= high:
        mid = (low + high) // 2
        chunk = list(range(mid, min(mid + 15, high + 1)))
        try:
            msgs = await bot.get_messages(chat_id, chunk)
            val = [m.id for m in msgs if m and not m.empty]
            if val:
                exact_min = min(val)
                high = mid - 1
            else:
                low = mid + 15
        except Exception:
            low = mid + 15

    return exact_min, exact_max

async def execute_channel_clone(session: CloneSession, user: dict):
    user_id = session.user_id
    source_chat = session.source_chat
    target_mode = session.target_mode
    target_val = session.target_val
    start_id = session.start_id
    end_id = session.end_id
    status_msg = session.status_msg

    stop_markup = InlineKeyboardMarkup([
        [InlineKeyboardButton("⏹️ Stop Cloning", callback_data="cb:stopclone")]
    ])

    try:
        source_chat_obj = await bot.get_chat(source_chat)
        source_title = source_chat_obj.title or str(source_chat)
    except Exception as e:
        await edit_text_safe(
            status_msg,
            f"❌ **Source Channel Error**\n\n"
            f"Channel `{source_chat}` ko access nahi kar paaye: `{e}`\n\n"
            "💡 *Agar private channel hai toh pehle bot ko us channel me Administrator banayein.*"
        )
        active_clones.pop(user_id, None)
        return

    dest_title = ""
    rel_folder = ""
    target_folder = ""

    if target_mode == "channel":
        try:
            target_chat_obj = await bot.get_chat(target_val)
            dest_title = target_chat_obj.title or str(target_val)
        except Exception as e:
            await edit_text_safe(
                status_msg,
                f"❌ **Destination Channel Error**\n\n"
                f"Target channel `{target_val}` ko access nahi kar paaye: `{e}`\n\n"
                "💡 *Bot ko target channel me Administrator banakar 'Post Messages' permission dein.*"
            )
            active_clones.pop(user_id, None)
            return
    else:
        # Drive mode
        target_folder = resolve_user_folder_path(user["base_folder"], str(target_val))
        rel_folder = get_relative_folder_name(target_folder, user["base_folder"])
        dest_title = f"Web Drive ({rel_folder})"

    # Auto-detect channel range if end_id not provided
    if not end_id:
        if status_msg:
            await edit_text_safe(
                status_msg,
                f"🔍 **Scanning Channel Structure...**\n\n"
                f"📡 **Source:** `{source_title}`\n"
                f"🎯 **Target:** `{dest_title}`\n\n"
                "⏳ Finding files and active message range in channel...",
                reply_markup=stop_markup
            )
        try:
            auto_min, auto_max = await fast_detect_range(source_chat)
            if start_id == 1 and auto_min > 1:
                curr_id = auto_min
            else:
                curr_id = start_id
            end_id = auto_max
        except Exception as e:
            print(f"[fast_detect_range error] {e}")
            curr_id = start_id
            end_id = None
    else:
        curr_id = start_id

    batch_size = 50
    consecutive_empty_batches = 0
    max_empty_batches = 10
    last_edit_time = time.time()
    total_to_scan = (end_id - curr_id + 1) if end_id else None

    while session.is_running:
        if end_id and curr_id > end_id:
            break

        this_batch_end = min(curr_id + batch_size - 1, end_id) if end_id else (curr_id + batch_size - 1)
        batch_ids = list(range(curr_id, this_batch_end + 1))
        if not batch_ids:
            break

        try:
            messages = await bot.get_messages(source_chat, batch_ids)
        except FloodWait as e:
            wait_s = int(getattr(e, 'value', 5) or 5)
            if status_msg:
                await edit_text_safe(status_msg, f"⏳ **Telegram rate limit active.** Auto-waiting `{wait_s}s`...", reply_markup=stop_markup)
            await asyncio.sleep(wait_s + 1)
            continue
        except Exception as e:
            print(f"[Clone get_messages error] {e}")
            break

        valid_msgs = [m for m in messages if m and not m.empty and not getattr(m, 'service', False)]
        if not valid_msgs:
            consecutive_empty_batches += 1
            if not end_id and consecutive_empty_batches >= max_empty_batches:
                break
        else:
            consecutive_empty_batches = 0

        for m in messages:
            if not session.is_running:
                break
            session.total_processed += 1

            if not m or m.empty or getattr(m, 'service', False):
                session.skipped_count += 1
                continue

            current_file_name = None

            if target_mode == "channel":
                chan_msg = None
                for attempt in range(5):
                    if not session.is_running:
                        break
                    try:
                        chan_msg = await m.copy(chat_id=target_val)
                        session.copied_count += 1
                        break
                    except FloodWait as e:
                        wait_s = int(getattr(e, 'value', 5) or 5)
                        if status_msg:
                            await edit_text_safe(status_msg, f"⏳ Rate limit: waiting `{wait_s}s`... (Copied: {session.copied_count})", reply_markup=stop_markup)
                        await asyncio.sleep(wait_s + 1)
                    except Exception as e:
                        print(f"[Clone copy to channel error] {e}")
                        session.failed_count += 1
                        break
                await asyncio.sleep(1.2)

            else:
                media = (
                    m.document or m.video or m.audio or
                    m.voice or m.video_note or
                    (m.photo[-1] if isinstance(m.photo, list) else m.photo)
                )
                if not media:
                    session.skipped_count += 1
                    continue

                file_size = getattr(media, "file_size", 0)
                file_name = getattr(media, "file_name", None)

                if not file_name:
                    if m.video:
                        file_name = f"video_{m.id}.mp4"
                    elif m.audio:
                        file_name = f"audio_{m.id}.mp3"
                    elif m.voice:
                        file_name = f"voice_{m.id}.ogg"
                    elif m.video_note:
                        file_name = f"videonote_{m.id}.mp4"
                    elif m.photo:
                        file_name = f"photo_{m.id}.jpg"
                    else:
                        file_name = f"file_{m.id}.bin"

                if m.caption:
                    t_match = re.search(r'(?:Title|Name)\s*:\s*([^\r\n]+)', m.caption, re.IGNORECASE)
                    if t_match:
                        extracted_name = re.sub(r'[*_`]', '', t_match.group(1)).strip()
                        if extracted_name and len(extracted_name) > 3:
                            if "." not in extracted_name and "." in (file_name or ""):
                                extracted_name += os.path.splitext(file_name)[1]
                            file_name = extracted_name

                current_file_name = file_name
                mime_type = getattr(media, "mime_type", None) or mimetypes.guess_type(file_name)[0] or "application/octet-stream"

                chan_msg = None
                for attempt in range(5):
                    if not session.is_running:
                        break
                    try:
                        chan_msg = await m.copy(
                            chat_id=CHANNEL_ID,
                            caption=f"Folder: `{target_folder}` | File: `{file_name}`"
                        )
                        break
                    except FloodWait as e:
                        wait_s = int(getattr(e, 'value', 5) or 5)
                        if status_msg:
                            await edit_text_safe(status_msg, f"⏳ Rate limit: waiting `{wait_s}s`... (Saved: {session.copied_count})", reply_markup=stop_markup)
                        await asyncio.sleep(wait_s + 1)
                    except Exception as e:
                        print(f"[Clone copy to storage error] {e}")
                        break

                if chan_msg:
                    share_token = secrets.token_urlsafe(12)
                    try:
                        conn = connect_db()
                        c = conn.cursor()
                        file_id = allocate_file_id(c)
                        c.execute(
                            """
                            INSERT INTO files
                                (message_id, name, size, mime_type, folder, share_token,
                                 user_id, caption, channel_id, created_at, file_unique_id, file_id)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            ON CONFLICT(channel_id, message_id) DO NOTHING
                            """,
                            (
                                chan_msg.id, file_name, file_size, mime_type, target_folder,
                                share_token, user["user_id"], chan_msg.caption or "",
                                CHANNEL_ID, chan_msg.date.isoformat(),
                                (channel_message_file(chan_msg) or {}).get("file_unique_id"),
                                file_id,
                            )
                        )
                        conn.commit()
                        conn.close()
                        session.copied_count += 1
                        if mime_type.startswith("video/") or mime_type.startswith("image/"):
                            asyncio.create_task(get_or_create_thumbnail(chan_msg.id))
                    except Exception as e:
                        print(f"[Clone db error] {e}")
                        session.failed_count += 1
                else:
                    session.failed_count += 1

                await asyncio.sleep(1.2)

            now = time.time()
            if now - last_edit_time > 3.5:
                progress_str = ""
                if total_to_scan:
                    pct = min(100, int((session.total_processed / total_to_scan) * 100))
                    bar = generate_progress_bar(pct)
                    progress_str = f"📊 **Progress:** `[{bar}]` `{pct}%` ({session.total_processed}/{total_to_scan})\n"
                else:
                    progress_str = f"📊 **Scanned:** `{session.total_processed}` messages\n"

                file_display = f"\n📄 **Current:** `{current_file_name[:35].replace('`', '')}`" if current_file_name else ""
                stat_text = (
                    "⚡ **Channel Cloning in Progress...**\n\n"
                    f"📡 **Source:** `{source_title}`\n"
                    f"🎯 **Target:** `{dest_title}`\n"
                    f"{progress_str}"
                    f"✅ **Copied:** `{session.copied_count}`\n"
                    f"⏭️ **Skipped:** `{session.skipped_count}`\n"
                    f"📍 **Message ID:** `#{m.id}`"
                    f"{file_display}\n\n"
                    "🛡️ *Background rate-pacing & FloodWait auto-recovery active.*"
                )
                if status_msg:
                    await edit_text_safe(status_msg, stat_text, reply_markup=stop_markup)
                last_edit_time = now

        curr_id = this_batch_end + 1

    is_cancelled = not session.is_running
    active_clones.pop(user_id, None)

    final_header = "⏹️ **Channel Clone Stopped by User**" if is_cancelled else "🎉 **Channel Clone Completed!** 🚀"
    final_card = (
        f"{final_header}\n\n"
        f"📡 **Source:** `{source_title}`\n"
        f"🎯 **Target:** `{dest_title}`\n"
        f"✅ **Total Copied:** `{session.copied_count}` items\n"
        f"⏭️ **Skipped:** `{session.skipped_count}`\n"
    )
    if session.failed_count > 0:
        final_card += f"⚠️ **Failed:** `{session.failed_count}` items\n"

    final_buttons = []
    if target_mode == "drive":
        folder_token = get_folder_share_token(target_folder, user["user_id"])
        folder_share_url = f"{BASE_URL}/share/{folder_token}"
        final_card += f"\n🌐 **Web Drive Folder Link:**\n`{folder_share_url}`"
        final_buttons.append([InlineKeyboardButton(f"📂 Open Folder ({rel_folder})", url=folder_share_url)])
        final_buttons.append([InlineKeyboardButton("📂 My Folders", callback_data="cb:myfolders")])
    else:
        final_buttons.append([InlineKeyboardButton("📂 My Folders", callback_data="cb:myfolders")])

    final_markup = InlineKeyboardMarkup(final_buttons)
    if status_msg:
        await edit_text_safe(status_msg, final_card, reply_markup=final_markup, disable_preview=True)
    else:
        await reply_text_safe(status_msg, final_card, reply_markup=final_markup, disable_preview=True)

@bot.on_message(filters.private & filters.text)
async def bot_text_router(client: Client, message: Message):
    text = (message.text or "").strip()
    u = get_or_create_bot_user(message.from_user)

    # Secret Channel Cloning commands (/clone, /clonechannel, /stopclone, /cancelclone)
    if text.lower() in ("/stopclone", "/cancelclone"):
        if not is_telegram_user_allowed(message.from_user):
            await reply_text_safe(message, "⛔ Access Restricted.")
            return
        sess = active_clones.get(message.from_user.id)
        if not sess or not sess.is_running:
            await reply_text_safe(message, "ℹ️ Koi active channel clone task running nahi hai.")
            return
        sess.is_running = False
        await reply_text_safe(message, "⏹️ **Stopping Clone Task...** Current batch complete hote hi ruk jayega.")
        return

    if text.lower().startswith(("/clone", "/clonechannel")):
        if not is_telegram_user_allowed(message.from_user):
            await reply_text_safe(
                message,
                "⛔ **Access Restricted**\n\n"
                "Ye ek secret admin command hai. Aap is command ko use karne ke liye authorized nahi hain."
            )
            return

        source_chat, target_val, start_id, end_id = parse_clone_args(text, message.reply_to_message)
        if not source_chat:
            secret_help = (
                "🔐 **Secret Telegram Channel Cloner** ⚡\n\n"
                "Aap kisi bhi Telegram channel ke sabhi files ya messages ko Web Drive ya kisi aur channel me clone kar sakte hain!\n\n"
                "📌 **Usage Formats:**\n\n"
                "1️⃣ **Clone to Web Drive Folder:**\n"
                "• `/clone @source_channel /Physics`\n"
                "• `/clone @source_channel /Physics 1 100` *(Start to End ID)*\n"
                "• `/clone -100123456789 /Notes` *(Private Channel ID)*\n\n"
                "2️⃣ **Clone to Another Telegram Channel:**\n"
                "• `/clone @source_channel @target_channel`\n"
                "• `/clone @source_channel -100987654321 1 500`\n\n"
                "3️⃣ **Clone via Telegram Message Links:**\n"
                "• `/clone https://t.me/source/10 https://t.me/source/150 /Lectures`\n\n"
                "4️⃣ **Forward & Reply:**\n"
                "• Channel ka koi bhi message forward karke reply karein:\n"
                "  `/clone /Physics`\n\n"
                "🛑 **Stop Clone:** `/stopclone` ya inline button dabayein.\n\n"
                "💡 *Note: Private channels ke liye bot ka us channel me Administrator hona zaroori hai.*"
            )
            await reply_text_safe(message, secret_help)
            return

        if message.from_user.id in active_clones and active_clones[message.from_user.id].is_running:
            await reply_text_safe(
                message,
                "⚠️ **Ek clone task pehle se running hai!**\n\n"
                "Pehle wale task ko cancel karne ke liye `/stopclone` likhein."
            )
            return

        # Determine target mode
        if not target_val:
            target_val = f"/{source_chat}".replace("@", "")

        is_target_channel = (
            str(target_val).startswith("@") or
            bool(re.match(r'^-?100\d+$', str(target_val))) or
            "t.me/" in str(target_val)
        )
        target_mode = "channel" if is_target_channel else "drive"
        if target_mode == "channel":
            c_target, _ = parse_link_or_chat(str(target_val))
            if c_target:
                target_val = c_target

        status_msg = await reply_text_safe(
            message,
            "🔄 **Initializing Channel Clone...** ⚡\n\n"
            f"📡 **Source:** `{source_chat}`\n"
            f"🎯 **Target:** `{target_val}`\n"
            f"📍 **Range:** `#{start_id}` to `{'#' + str(end_id) if end_id else 'Latest'}`\n\n"
            "⏳ Connecting to channel and verifying permissions...",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("⏹️ Stop Cloning", callback_data="cb:stopclone")]
            ])
        )

        session = CloneSession(
            user_id=message.from_user.id,
            source_chat=source_chat,
            target_mode=target_mode,
            target_val=target_val,
            start_id=start_id,
            end_id=end_id
        )
        session.status_msg = status_msg
        active_clones[message.from_user.id] = session

        task = asyncio.create_task(execute_channel_clone(session, u))
        session.task = task
        return

    # 1. /start or /help
    if text.lower() in ("/start", "/help"):
        rel_active = get_relative_folder_name(u["active_folder"], u["base_folder"])
        root_token = get_folder_share_token(u["base_folder"], u["user_id"])
        root_share_url = f"{BASE_URL}/share/{root_token}"

        welcome_text = (
            "👋 **Namaste! Welcome to TG-Cloud Drive Bot** 🚀\n\n"
            f"Aapka personal dedicated drive space tayyar hai:\n"
            f"👤 **User Space:** `{u['base_folder']}`\n"
            f"🎯 **Active Target:** `{rel_active}`\n\n"
            "Mujhe koi bhi **video, movie, document, ya audio** forward ya send kijiye, wo seedha aapke folder me store hogi!\n\n"
            "✨ **Main Commands:**\n"
            "• `/folders` - Apne sabhi folders aur file counts dekhein\n"
            "• `/newfolder <name>` - Naya folder banayein (jaise `/newfolder Movies`)\n"
            "• `/delfolder <name>` - Folder aur uski sabhi files delete karein\n"
            "• `/share` - Apne current active folder ka public share link paayein\n"
            "• `/root` ya `/resetfolder` - Wapas apne main root folder me jayein\n"
            "• `/files` - Current folder ki uploaded files dekhein\n"
            "• *Fast Switch:* Bas `/<folder_name>` likhein (e.g. `/movies` ya `/notes`)\n\n"
            f"🌐 **Aapka Personal Web Drive Link:**\n{root_share_url}"
        )
        await reply_text_safe(
            message,
            welcome_text,
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🌐 Open My Drive Space", url=root_share_url)],
                [
                    InlineKeyboardButton("📂 My Folders", callback_data="cb:myfolders"),
                    InlineKeyboardButton("🔗 Share Active Folder", callback_data="cb:share_active")
                ]
            ]),
            disable_preview=True
        )
        return

    # 2. /id or /myid
    if text.lower() in ("/id", "/myid"):
        rel_active = get_relative_folder_name(u["active_folder"], u["base_folder"])
        await reply_text_safe(
            message,
            f"👤 **Your Telegram ID:** `{message.from_user.id}`\n"
            f"📛 **Username:** @{message.from_user.username or 'none'}\n"
            f"📂 **Personal Space:** `{u['base_folder']}`\n"
            f"🎯 **Active Folder:** `{rel_active}`"
        )
        return

    # 3. /folders or /myfolders or /list
    if text.lower() in ("/folders", "/myfolders", "/list"):
        msg_text, markup = await build_folders_view(u)
        await reply_text_safe(message, msg_text, reply_markup=markup, disable_preview=True)
        return

    # 4. /newfolder or /mkdir or /create
    if text.lower().startswith(("/newfolder", "/mkdir", "/create")):
        parts = text.split(maxsplit=1)
        if len(parts) < 2 or not parts[1].strip():
            await reply_text_safe(
                message,
                "⚠️ **Folder ka naam likhein!**\n\n"
                "Example:\n"
                "• `/newfolder Movies`\n"
                "• `/newfolder Chemistry/Lec1`\n"
                "• `/newfolder WebSeries`"
            )
            return

        raw_name = parts[1].strip()
        target_path = resolve_user_folder_path(u["base_folder"], raw_name)
        token = get_folder_share_token(target_path, u["user_id"])
        set_user_active_folder(u["user_id"], target_path)

        rel_name = get_relative_folder_name(target_path, u["base_folder"])
        share_url = f"{BASE_URL}/share/{token}"

        await reply_text_safe(
            message,
            "✅ **Naya Folder Ban Gaya & Active Set Ho Gaya!** 📂\n\n"
            f"📁 **Folder:** `{rel_name}`\n"
            f"🎯 **Full Path:** `{target_path}`\n\n"
            f"🌐 **Public Web Share Link:**\n`{share_url}`\n\n"
            f"Ab aap jo bhi video ya file send/forward karenge, wo automatically **`{rel_name}`** me save hogi! 🚀",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton(f"🌐 Open {rel_name} in Web", url=share_url)],
                [InlineKeyboardButton("📂 All Folders", callback_data="cb:myfolders")]
            ]),
            disable_preview=True
        )
        return

    # 5. /delfolder or /deletefolder or /rmdir
    if text.lower().startswith(("/delfolder", "/deletefolder", "/rmdir")):
        parts = text.split(maxsplit=1)
        if len(parts) < 2 or not parts[1].strip():
            await reply_text_safe(
                message,
                "⚠️ **Folder ka naam likhein jise delete karna hai!**\n\n"
                "Example:\n"
                "• `/delfolder Movies`\n"
                "• `/delfolder Chemistry/Lec1`\n\n"
                "💡 *Apne sabhi folders dekhne ke liye `/folders` likhein.*"
            )
            return

        raw_name = parts[1].strip()
        target_path = resolve_user_folder_path(u["base_folder"], raw_name)
        rel_name = get_relative_folder_name(target_path, u["base_folder"])

        if target_path == u["base_folder"]:
            await reply_text_safe(message, "⛔ **Aap apna main root folder delete nahi kar sakte.**")
            return

        conn = connect_db()
        c = conn.cursor()
        c.execute("SELECT id FROM folders WHERE path = ?", (target_path,))
        row = c.fetchone()
        if not row:
            conn.close()
            await reply_text_safe(
                message,
                f"❌ **Folder `{rel_name}` nahi mila!**\n\n"
                "Apne sabhi folders dekhne ke liye `/folders` likhein."
            )
            return

        fid = row[0]
        c.execute(
            "SELECT COUNT(*), COALESCE(SUM(size), 0) FROM files "
            "WHERE channel_id = ? AND (folder = ? OR folder LIKE ?)",
            (CHANNEL_ID, target_path, target_path + "/%"),
        )
        cnt, sz = c.fetchone()
        conn.close()

        await reply_text_safe(
            message,
            "⚠️ **Folder Deletion Confirmation** 🗑️\n\n"
            f"📁 **Target Folder:** `{rel_name}`\n"
            f"📊 **Files Inside:** {cnt} files ({format_size_human(sz)})\n\n"
            "❗ *Kya aap sach me is folder aur iski sabhi files ko permanently delete karna chahte hain?*",
            reply_markup=InlineKeyboardMarkup([
                [
                    InlineKeyboardButton("🗑️ Haan, Delete Karein", callback_data=f"cb:del_cf:{fid}"),
                    InlineKeyboardButton("❌ Cancel", callback_data="cb:del_cn")
                ]
            ]),
            disable_preview=True
        )
        return

    # 5. /share or /sharefolder
    if text.lower().startswith(("/share", "/sharefolder")):
        parts = text.split(maxsplit=1)
        if len(parts) > 1 and parts[1].strip():
            target_path = resolve_user_folder_path(u["base_folder"], parts[1].strip())
        else:
            target_path = u["active_folder"]

        token = get_folder_share_token(target_path, u["user_id"])
        rel_name = get_relative_folder_name(target_path, u["base_folder"])
        share_url = f"{BASE_URL}/share/{token}"

        await reply_text_safe(
            message,
            "🌐 **Public Folder Share Link Tayyar Hai!** 🔗\n\n"
            f"📁 **Folder:** `{rel_name}`\n\n"
            f"🔗 **Link:**\n`{share_url}`\n\n"
            "💡 *Is link ko kisi ke sath bhi share karein. Koi bhi browser me bina login ke sabhi files dekh sakta hai aur video stream kar sakta hai!*",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton(f"🌐 Open {rel_name}", url=share_url)],
                [InlineKeyboardButton("📂 View All Folders", callback_data="cb:myfolders")]
            ]),
            disable_preview=True
        )
        return

    # 6. /resetfolder or /root or /home
    if text.lower() in ("/resetfolder", "/root", "/home"):
        set_user_active_folder(u["user_id"], u["base_folder"])
        root_token = get_folder_share_token(u["base_folder"], u["user_id"])
        root_share_url = f"{BASE_URL}/share/{root_token}"

        await reply_text_safe(
            message,
            "🏠 **Root Folder Selected!**\n\n"
            f"🎯 Active folder wapas root (`{u['base_folder']}`) set ho gaya hai.\n\n"
            "Ab aane wali sabhi files aapke main space me store hongi.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🌐 Open My Drive", url=root_share_url)],
                [InlineKeyboardButton("📂 View Folders", callback_data="cb:myfolders")]
            ]),
            disable_preview=True
        )
        return

    # 7. /files or /status
    if text.lower() in ("/files", "/status"):
        rel_active = get_relative_folder_name(u["active_folder"], u["base_folder"])
        conn = connect_db()
        c = conn.cursor()
        c.execute(
            "SELECT name, size, share_token, message_id FROM files "
            "WHERE channel_id = ? AND folder = ? ORDER BY id DESC LIMIT 15",
            (CHANNEL_ID, u["active_folder"]),
        )
        files = c.fetchall()
        conn.close()

        if not files:
            await reply_text_safe(
                message,
                f"📂 **Folder:** `{rel_active}`\n\n"
                "*(Is folder me abhi koi files nahi hain.)*\n\n"
                "💡 Video ya koi bhi file bhej kar upload karein!"
            )
            return

        lines = [f"📁 **Files in `{rel_active}` ({len(files)} items):**\n"]
        for name, sz, stk, mid in files:
            stream_link = f"{BASE_URL}/f/{stk}"
            lines.append(f"• `{name}` ({format_size_human(sz)})\n  🎬 [Stream / Watch]({stream_link})")

        token = get_folder_share_token(u["active_folder"], u["user_id"])
        fshare = f"{BASE_URL}/share/{token}"
        await reply_text_safe(
            message,
            "\n".join(lines),
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton(f"🌐 Open {rel_active} in Browser", url=fshare)]
            ]),
            disable_preview=True
        )
        return

    # 8. Check if text is a folder path (e.g. "/movies" or "/Chemistry/Lec1" or "/folder /movies")
    folder_cmd = parse_folder_command(text)
    if folder_cmd:
        target_path = resolve_user_folder_path(u["base_folder"], folder_cmd)
        token = get_folder_share_token(target_path, u["user_id"])
        rel_name = get_relative_folder_name(target_path, u["base_folder"])

        # Check if user is replying to an existing file message to MOVE it
        if message.reply_to_message:
            replied = message.reply_to_message
            target_token = None
            m = re.search(r'/f/([a-zA-Z0-9_\-]+)', replied.text or "")
            if m:
                target_token = m.group(1)
            elif replied.reply_markup and replied.reply_markup.inline_keyboard:
                for row in replied.reply_markup.inline_keyboard:
                    for btn in row:
                        if btn.url:
                            bm = re.search(r'/f/([a-zA-Z0-9_\-]+)', btn.url)
                            if bm:
                                target_token = bm.group(1)
                                break
                    if target_token:
                        break

            if target_token:
                conn = connect_db()
                c = conn.cursor()
                c.execute("UPDATE files SET folder = ? WHERE share_token = ?", (target_path, target_token))
                c.execute("SELECT name FROM files WHERE share_token = ?", (target_token,))
                row = c.fetchone()
                conn.commit()
                conn.close()

                file_display_name = row[0] if row else "File"
                set_user_active_folder(u["user_id"], target_path)
                share_url = f"{BASE_URL}/share/{token}"
                await reply_text_safe(
                    message,
                    f"✅ **Moved Successfully!**\n\n"
                    f"📄 `{file_display_name}` ko **`{rel_name}`** folder me move kar diya gaya hai.\n\n"
                    f"🎯 Aane wali sabhi files ke liye bhi active folder **`{rel_name}`** set ho gaya hai!",
                    reply_markup=InlineKeyboardMarkup([
                        [InlineKeyboardButton(f"🌐 Open {rel_name}", url=share_url)]
                    ]),
                    disable_preview=True
                )
                return

        # If not replying, switch active folder
        set_user_active_folder(u["user_id"], target_path)
        share_url = f"{BASE_URL}/share/{token}"
        await reply_text_safe(
            message,
            f"📂 **Active Folder Set:** `{rel_name}`\n\n"
            f"Ab aap jo bhi files ya forwarded videos bhejenge, wo automatically **`{rel_name}`** folder me store hongi! 🚀\n\n"
            f"💡 *Abhi apni video/file forward kijiye!*",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton(f"🌐 Open {rel_name}", url=share_url)],
                [InlineKeyboardButton("📂 My Folders", callback_data="cb:myfolders")]
            ]),
            disable_preview=True
        )
        return

    # Fallback for generic text
    rel_active = get_relative_folder_name(u["active_folder"], u["base_folder"])
    await reply_text_safe(
        message,
        f"📁 **Send or forward any file, video, or document here!**\n\n"
        f"🎯 **Target Folder:** `{rel_active}`\n\n"
        "💡 *Tips:*\n"
        "• Naya folder banane ke liye `/newfolder <name>` likhein.\n"
        "• Folder select karne ke liye bas `/movies` ya `/notes` bhej dijiye.\n"
        "• Sabhi folders dekhne ke liye `/folders` likhein.\n"
        "• Folder ka share link paane ke liye `/share` likhein.\n"
        "• Root folder wapas select karne ke liye `/root` likhein."
    )

@bot.on_callback_query()
async def bot_callback_router(client: Client, query: CallbackQuery):
    data = query.data or ""
    user = query.from_user
    if not user:
        return
    u = get_or_create_bot_user(user)

    if data.startswith("cb:sw:"):
        fid_str = data.split(":", 2)[2]
        try:
            fid = int(fid_str)
        except ValueError:
            return
        conn = connect_db()
        c = conn.cursor()
        c.execute("SELECT path, share_token FROM folders WHERE id = ?", (fid,))
        row = c.fetchone()
        conn.close()
        if not row:
            await query.answer("Folder not found!", show_alert=True)
            return

        fpath, ftoken = row
        # Security check: verify this folder belongs to this user
        if not (fpath == u["base_folder"] or fpath.startswith(u["base_folder"] + "/")):
            await query.answer("Aap sirf apne folders me switch kar sakte hain!", show_alert=True)
            return

        set_user_active_folder(u["user_id"], fpath)
        rel_name = get_relative_folder_name(fpath, u["base_folder"])
        await query.answer(f"Switched to {rel_name} ✅")
        share_url = f"{BASE_URL}/share/{ftoken}"
        await reply_text_safe(
            query.message,
            f"📂 **Active Folder Switched to:** `{rel_name}`\n\n"
            f"Ab sabhi uploaded/forwarded files yahan save hongi! 🚀",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton(f"🌐 Open {rel_name}", url=share_url)],
                [InlineKeyboardButton("📂 View Folders", callback_data="cb:myfolders")]
            ]),
            disable_preview=True
        )
        return

    elif data.startswith("cb:sh:"):
        fid_str = data.split(":", 2)[2]
        try:
            fid = int(fid_str)
        except ValueError:
            return
        conn = connect_db()
        c = conn.cursor()
        c.execute("SELECT path, share_token FROM folders WHERE id = ?", (fid,))
        row = c.fetchone()
        conn.close()
        if not row:
            await query.answer("Folder not found!", show_alert=True)
            return

        fpath, ftoken = row
        rel_name = get_relative_folder_name(fpath, u["base_folder"])
        share_url = f"{BASE_URL}/share/{ftoken}"
        await query.answer("Share link fetched!")
        await reply_text_safe(
            query.message,
            f"🌐 **Public Share Link for `{rel_name}`:**\n\n"
            f"`{share_url}`",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton(f"🌐 Open {rel_name}", url=share_url)]
            ]),
            disable_preview=True
        )
        return

    elif data == "cb:share_active":
        token = get_folder_share_token(u["active_folder"], u["user_id"])
        rel_name = get_relative_folder_name(u["active_folder"], u["base_folder"])
        share_url = f"{BASE_URL}/share/{token}"
        await query.answer("Active folder share link!")
        await reply_text_safe(
            query.message,
            f"🌐 **Share Link for Active Folder (`{rel_name}`):**\n\n"
            f"`{share_url}`",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton(f"🌐 Open {rel_name}", url=share_url)]
            ]),
            disable_preview=True
        )
        return

    elif data == "cb:root":
        set_user_active_folder(u["user_id"], u["base_folder"])
        token = get_folder_share_token(u["base_folder"], u["user_id"])
        share_url = f"{BASE_URL}/share/{token}"
        await query.answer("Switched to Root ✅")
        await reply_text_safe(
            query.message,
            f"🏠 **Switched to Root Folder!**\n\n`{u['base_folder']}`",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🌐 Open Root Drive", url=share_url)],
                [InlineKeyboardButton("📂 View Folders", callback_data="cb:myfolders")]
            ]),
            disable_preview=True
        )
        return

    elif data == "cb:myfolders":
        await query.answer()
        msg_text, markup = await build_folders_view(u)
        await reply_text_safe(query.message, msg_text, reply_markup=markup, disable_preview=True)
        return

    elif data.startswith("cb:del_ask:"):
        fid_str = data.split(":", 2)[2]
        try:
            fid = int(fid_str)
        except ValueError:
            return
        conn = connect_db()
        c = conn.cursor()
        c.execute("SELECT path FROM folders WHERE id = ?", (fid,))
        row = c.fetchone()
        if not row:
            conn.close()
            await query.answer("Folder not found!", show_alert=True)
            return

        fpath = row[0]
        if not fpath.startswith(u["base_folder"] + "/"):
            conn.close()
            await query.answer("Aap sirf apna subfolder delete kar sakte hain!", show_alert=True)
            return

        c.execute(
            "SELECT COUNT(*), COALESCE(SUM(size), 0) FROM files "
            "WHERE channel_id = ? AND (folder = ? OR folder LIKE ?)",
            (CHANNEL_ID, fpath, fpath + "/%"),
        )
        cnt, sz = c.fetchone()
        conn.close()

        rel_name = get_relative_folder_name(fpath, u["base_folder"])
        await query.answer()
        await reply_text_safe(
            query.message,
            "⚠️ **Confirm Delete Folder?** 🗑️\n\n"
            f"📁 **Folder:** `{rel_name}`\n"
            f"📊 **Files Inside:** {cnt} files ({format_size_human(sz)})\n\n"
            "❗ *Ye folder aur iski sabhi files Telegram Channel aur TG-Drive se permanent delete ho jayengi.*",
            reply_markup=InlineKeyboardMarkup([
                [
                    InlineKeyboardButton("🗑️ Haan, Delete Karein", callback_data=f"cb:del_cf:{fid}"),
                    InlineKeyboardButton("❌ Cancel", callback_data="cb:del_cn")
                ]
            ]),
            disable_preview=True
        )
        return

    elif data.startswith("cb:del_cf:"):
        fid_str = data.split(":", 2)[2]
        try:
            fid = int(fid_str)
        except ValueError:
            return
        conn = connect_db()
        c = conn.cursor()
        c.execute("SELECT path FROM folders WHERE id = ?", (fid,))
        row = c.fetchone()
        conn.close()
        if not row:
            await query.answer("Folder already deleted or not found!", show_alert=True)
            return

        fpath = row[0]
        rel_name = get_relative_folder_name(fpath, u["base_folder"])
        ok, err_msg, del_cnt = await perform_delete_folder(fpath, u["user_id"])
        if not ok:
            await query.answer(f"Error: {err_msg}", show_alert=True)
            return

        await query.answer("Folder deleted successfully! 🗑️")
        await reply_text_safe(
            query.message,
            f"✅ **Folder Deleted Successfully!** 🗑️\n\n"
            f"📁 Folder **`{rel_name}`** aur uski **{del_cnt} files** delete kar di gayi hain.\n\n"
            f"🎯 Active folder wapas root (`{u['base_folder']}`) set ho gaya hai.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("📂 View Folders", callback_data="cb:myfolders")]
            ]),
            disable_preview=True
        )
        return

    elif data == "cb:del_cn":
        await query.answer("Deletion cancelled")
        await reply_text_safe(
            query.message,
            "❌ **Folder Deletion Cancelled**",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("📂 View Folders", callback_data="cb:myfolders")]
            ]),
            disable_preview=True
        )
        return

    elif data == "cb:stopclone":
        sess = active_clones.get(user.id)
        if not sess or not sess.is_running:
            await query.answer("Koi active clone task running nahi hai!", show_alert=True)
            return
        sess.is_running = False
        await query.answer("⏹️ Cloning request received, stopping...")
        return

BATCH_DEBOUNCE_DELAY = 2.0

class UserBatchCollector:
    def __init__(self, user_id: int, user: dict, target_folder: str):
        self.user_id = user_id
        self.user = user
        self.target_folder = target_folder
        self.items = []
        self.timer_handle = None
        self.status_msg = None
        self.is_notified = False

active_user_batches: dict[int, UserBatchCollector] = {}

async def finalize_user_batch(user_id: int):
    collector = active_user_batches.pop(user_id, None)
    if not collector or not collector.items:
        return
    if collector.timer_handle:
        try:
            collector.timer_handle.cancel()
        except Exception:
            pass
        collector.timer_handle = None

    if len(collector.items) == 1:
        item = collector.items[0]
        await media_processing_queue.put({
            "mode": "single",
            "message": item["message"],
            "user": collector.user,
            "target_folder": item["target_folder"],
            "file_name": item["file_name"],
            "file_size": item["file_size"],
            "mime_type": item["mime_type"],
            "status_msg": collector.status_msg
        })
    else:
        await media_processing_queue.put({
            "mode": "batch",
            "user": collector.user,
            "target_folder": collector.target_folder,
            "items": collector.items,
            "status_msg": collector.status_msg,
            "first_message": collector.items[0]["message"]
        })

@bot.on_message(
    filters.private & (
        filters.document | filters.video | filters.audio |
        filters.photo | filters.voice | filters.video_note
    )
)
async def bot_media_receiver(client: Client, message: Message):
    if not is_telegram_user_allowed(message.from_user):
        await reply_text_safe(
            message,
            f"⛔ **Access Restricted**\n\n"
            f"Aap is bot par files upload karne ke liye authorized nahi hain.\n"
            f"Aapka Telegram ID: `{message.from_user.id}`\n\n"
            f"Kripya admin ko bolkar `.env` me `ALLOWED_TELEGRAM_USERS` me apna ID add karwayein."
        )
        return

    u = get_or_create_bot_user(message.from_user)
    user_id = message.from_user.id

    # Determine media object
    media = (
        message.document or message.video or message.audio or
        message.voice or message.video_note or
        (message.photo[-1] if isinstance(message.photo, list) else message.photo)
    )

    # Extract file metadata
    file_size = getattr(media, "file_size", 0)
    file_name = getattr(media, "file_name", None)

    if not file_name:
        if message.video:
            file_name = f"video_{message.id}.mp4"
        elif message.audio:
            file_name = f"audio_{message.id}.mp3"
        elif message.voice:
            file_name = f"voice_{message.id}.ogg"
        elif message.video_note:
            file_name = f"videonote_{message.id}.mp4"
        elif message.photo:
            file_name = f"photo_{message.id}.jpg"
        else:
            file_name = f"file_{message.id}.bin"

    # Smart Title Extraction: If caption has Title: ... (common in forwarded bot messages)
    if message.caption:
        t_match = re.search(r'(?:Title|Name)\s*:\s*([^\r\n]+)', message.caption, re.IGNORECASE)
        if t_match:
            extracted_name = re.sub(r'[*_`]', '', t_match.group(1)).strip()
            if extracted_name and len(extracted_name) > 3:
                if "." not in extracted_name and "." in (file_name or ""):
                    extracted_name += os.path.splitext(file_name)[1]
                file_name = extracted_name

    mime_type = getattr(media, "mime_type", None) or mimetypes.guess_type(file_name)[0] or "application/octet-stream"

    # Determine target folder:
    target_folder = None
    if message.caption:
        cap = message.caption.strip()
        if cap.startswith("/"):
            target_folder = resolve_user_folder_path(u["base_folder"], cap.split("\n")[0].strip())
        elif cap.lower().startswith("folder:"):
            target_folder = resolve_user_folder_path(u["base_folder"], cap.split(":", 1)[1].strip().split("\n")[0].strip())

    if not target_folder:
        target_folder = u["active_folder"]

    # Add to user batch collector
    if user_id not in active_user_batches:
        collector = UserBatchCollector(user_id=user_id, user=u, target_folder=target_folder)
        active_user_batches[user_id] = collector
    else:
        collector = active_user_batches[user_id]
        if target_folder:
            collector.target_folder = target_folder

    collector.items.append({
        "message": message,
        "file_name": file_name,
        "file_size": file_size,
        "mime_type": mime_type,
        "target_folder": target_folder
    })

    # If 2 or more files detected and not yet notified, send exactly ONE notification message
    if len(collector.items) == 2 and not collector.is_notified:
        collector.is_notified = True
        rel_folder = get_relative_folder_name(collector.target_folder, u["base_folder"])
        collector.status_msg = await reply_text_safe(
            collector.items[0]["message"],
            f"📦 **Bulk Forwarding Detected!**\n\n"
            f"📂 Target Folder: `{rel_folder}`\n"
            f"⏳ Gathering all files... Ek sath progress card me update hoga (zero chat spam)!"
        )

    # Cancel previous timer and debounce
    if collector.timer_handle:
        try:
            collector.timer_handle.cancel()
        except Exception:
            pass

    loop = asyncio.get_running_loop()
    if len(collector.items) >= 100:
        asyncio.create_task(finalize_user_batch(user_id))
    else:
        collector.timer_handle = loop.call_later(
            BATCH_DEBOUNCE_DELAY,
            lambda uid=user_id: asyncio.create_task(finalize_user_batch(uid))
        )

async def process_single_job(job: dict):
    message = job["message"]
    status_msg = job.get("status_msg")
    u = job["user"]
    target_folder = job["target_folder"]
    file_name = job["file_name"]
    file_size = job["file_size"]
    mime_type = job["mime_type"]

    if not status_msg:
        status_msg = await reply_text_safe(message, "⚡ Processing file & generating stream link...")

    chan_msg = None
    for attempt in range(6):
        try:
            chan_msg = await message.copy(
                chat_id=CHANNEL_ID,
                caption=f"Folder: `{target_folder}` | File: `{file_name}`"
            )
            break
        except FloodWait as e:
            wait_time = int(getattr(e, 'value', 5) or 5)
            print(f"[FloodWait] Telegram asked to wait {wait_time}s for '{file_name}'")
            if status_msg:
                await edit_text_safe(
                    status_msg,
                    f"⏳ **Telegram rate limit active.**\n\nAuto-waiting `{wait_time}s` before saving `{file_name}`..."
                )
            await asyncio.sleep(wait_time + 1)
        except Exception as e:
            if status_msg:
                await edit_text_safe(status_msg, f"❌ Failed to store file in Telegram Channel: {e}")
            return

    if not chan_msg:
        if status_msg:
            await edit_text_safe(status_msg, "❌ Failed to store file after multiple retries.")
        return

    # Generate unique share tokens
    share_token = secrets.token_urlsafe(12)
    folder_token = get_folder_share_token(target_folder, u["user_id"])

    # Save file metadata in Turso
    conn = connect_db()
    c = conn.cursor()
    file_id = allocate_file_id(c)
    c.execute(
        """
        INSERT INTO files
            (message_id, name, size, mime_type, folder, share_token, user_id,
             caption, channel_id, created_at, file_unique_id, file_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(channel_id, message_id) DO NOTHING
        """,
        (
            chan_msg.id, file_name, file_size, mime_type, target_folder, share_token,
            u["user_id"], chan_msg.caption or "", CHANNEL_ID, chan_msg.date.isoformat(),
            (channel_message_file(chan_msg) or {}).get("file_unique_id"),
            file_id,
        )
    )
    conn.commit()
    conn.close()

    if mime_type.startswith("video/") or mime_type.startswith("image/"):
        asyncio.create_task(get_or_create_thumbnail(chan_msg.id))

    # Build links
    quoted_name = urllib.parse.quote(file_name)
    web_stream_url = f"{BASE_URL}/f/{share_token}"
    direct_stream_url = f"{BASE_URL}/stream/{chan_msg.id}/{quoted_name}?token={share_token}"
    direct_download_url = f"{BASE_URL}/dl/{chan_msg.id}/{quoted_name}?token={share_token}"
    folder_share_url = f"{BASE_URL}/share/{folder_token}"

    rel_folder = get_relative_folder_name(target_folder, u["base_folder"])
    safe_file_name = file_name.replace("`", "'")
    size_str = format_size_human(file_size)

    response_text = (
        "✅ **File Stored in Your Cloud Folder!** 🚀\n\n"
        f"📁 **File Name:** `{safe_file_name}`\n"
        f"📦 **Size:** `{size_str}`\n"
        f"📂 **Folder:** `{rel_folder}`\n\n"
        f"🎬 **Web Stream (Online Video Player):**\n`{web_stream_url}`\n\n"
        f"⚡ **Direct Stream (VLC/Player):**\n`{direct_stream_url}`\n\n"
        f"📥 **Fast Download Link:**\n`{direct_download_url}`\n\n"
        f"🌐 **Folder Share Link ({rel_folder}):**\n`{folder_share_url}`\n\n"
        "💡 *Folder change karne ke liye /folders use karein ya naya folder banane ke liye `/newfolder <naam>` likhein.*"
    )

    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🎬 Watch / Stream in Browser", url=web_stream_url)
        ],
        [
            InlineKeyboardButton(f"📂 Open Folder ({rel_folder})", url=folder_share_url),
            InlineKeyboardButton("📥 Fast Download", url=direct_download_url)
        ],
        [
            InlineKeyboardButton("📂 My Folders", callback_data="cb:myfolders")
        ]
    ])

    if status_msg:
        await edit_text_safe(status_msg, response_text, reply_markup=keyboard, disable_preview=True)
    else:
        await reply_text_safe(message, response_text, reply_markup=keyboard, disable_preview=True)

    await asyncio.sleep(1.2)

async def process_batch_job(job: dict):
    u = job["user"]
    target_folder = job["target_folder"]
    items = job["items"]
    status_msg = job.get("status_msg")
    first_message = job["first_message"]
    total = len(items)

    rel_folder = get_relative_folder_name(target_folder, u["base_folder"])

    if not status_msg:
        status_msg = await reply_text_safe(
            first_message,
            f"📦 **Starting Batch Upload ({total} Files)...**\n📂 Target Folder: `{rel_folder}`"
        )

    processed_files = []
    failed_files = 0
    last_edit_time = 0.0

    for idx, item in enumerate(items, 1):
        file_name = item["file_name"]
        file_size = item["file_size"]
        mime_type = item["mime_type"]
        item_folder = item.get("target_folder") or target_folder
        msg = item["message"]

        chan_msg = None
        for attempt in range(6):
            try:
                chan_msg = await msg.copy(
                    chat_id=CHANNEL_ID,
                    caption=f"Folder: `{item_folder}` | File: `{file_name}`"
                )
                break
            except FloodWait as e:
                wait_time = int(getattr(e, 'value', 5) or 5)
                print(f"[FloodWait] Telegram asked to wait {wait_time}s on '{file_name}'")
                if status_msg:
                    await edit_text_safe(
                        status_msg,
                        f"⏳ **Telegram rate limit active.**\nAuto-waiting `{wait_time}s`... ({len(processed_files)}/{total} files saved)"
                    )
                await asyncio.sleep(wait_time + 1)
            except Exception as e:
                print(f"[process_batch_job copy error] {file_name}: {e}")
                break

        if chan_msg:
            share_token = secrets.token_urlsafe(12)
            try:
                conn = connect_db()
                c = conn.cursor()
                file_id = allocate_file_id(c)
                c.execute(
                    """
                    INSERT INTO files
                        (message_id, name, size, mime_type, folder, share_token, user_id,
                         caption, channel_id, created_at, file_unique_id, file_id)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(channel_id, message_id) DO NOTHING
                    """,
                    (
                        chan_msg.id, file_name, file_size, mime_type, item_folder,
                        share_token, u["user_id"], chan_msg.caption or "", CHANNEL_ID,
                        chan_msg.date.isoformat(),
                        (channel_message_file(chan_msg) or {}).get("file_unique_id"),
                        file_id,
                    )
                )
                conn.commit()
                conn.close()
                processed_files.append({"name": file_name, "size": file_size, "token": share_token})
                if mime_type.startswith("video/") or mime_type.startswith("image/"):
                    asyncio.create_task(get_or_create_thumbnail(chan_msg.id))
            except Exception as e:
                print(f"[process_batch_job db error] {e}")
                failed_files += 1
        else:
            failed_files += 1

        # Throttle progress edits: update every 3 seconds or on first/last item
        now = time.time()
        if (now - last_edit_time > 3.0) or (idx == 1) or (idx == total):
            percent = int((idx / total) * 100)
            bar = generate_progress_bar(percent)
            safe_name = file_name[:35].replace("`", "'")
            status_text = (
                f"📦 **Bulk Uploading to Cloud Drive...** ⚡\n\n"
                f"📂 **Folder:** `{rel_folder}`\n"
                f"📊 **Progress:** `[{bar}]` `{percent}%`\n"
                f"📁 **Processed:** `{idx}/{total}` files\n"
                f"📄 **Current:** `{safe_name}`\n\n"
                f"🛡️ *Flood protection active (Single live status message).* "
            )
            if status_msg:
                await edit_text_safe(status_msg, status_text)
            last_edit_time = now

        # Pacing between copies avoids triggering Telegram channel flood limit
        await asyncio.sleep(1.2)

    # All files in batch processed! Build final summary card
    folder_token = get_folder_share_token(target_folder, u["user_id"])
    folder_share_url = f"{BASE_URL}/share/{folder_token}"
    total_size = sum(f["size"] for f in processed_files)
    total_size_str = format_size_human(total_size)

    final_card = (
        "🎉 **Bulk Upload Complete!** 🚀\n\n"
        f"📂 **Folder:** `{rel_folder}`\n"
        f"✅ **Files Saved:** `{len(processed_files)} / {total}`\n"
        f"💾 **Total Size:** `{total_size_str}`\n\n"
        f"🌐 **Open Folder in Web Drive:**\n`{folder_share_url}`\n\n"
        f"💡 *Saare {len(processed_files)} files aapke `{rel_folder}` folder me organize ho chuke hain.*"
    )
    if failed_files > 0:
        final_card += f"\n⚠️ *{failed_files} file(s) could not be saved.*"

    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton(f"📂 Open Folder ({rel_folder})", url=folder_share_url)
        ],
        [
            InlineKeyboardButton("📂 My Folders", callback_data="cb:myfolders")
        ]
    ])

    if status_msg:
        await edit_text_safe(status_msg, final_card, reply_markup=keyboard, disable_preview=True)
    else:
        await reply_text_safe(first_message, final_card, reply_markup=keyboard, disable_preview=True)

def verify_auth(password: str):
    if not ADMIN_PASS:
        raise HTTPException(status_code=503, detail="Admin password is not configured")
    if not secrets.compare_digest(password, ADMIN_PASS):
        raise HTTPException(status_code=401, detail="Invalid Admin Password")


def get_drive_access(request: Request, x_auth: str) -> dict:
    if x_auth:
        verify_auth(x_auth)
        return {"admin": True, "owner_user_id": None}

    user = get_authenticated_user_context(request)
    if user["role"] == "guest":
        raise HTTPException(status_code=403, detail="Guest sessions cannot access drive files.")
    if user["role"] in {"admin", "super_admin"}:
        return {"admin": True, "owner_user_id": None}
    if user["role"] != "user":
        raise HTTPException(status_code=403, detail="This account cannot access drive files.")
    return {"admin": False, "owner_user_id": user["_internal_id"]}


def has_legacy_admin_session(request: Request) -> bool:
    token = request.cookies.get(LEGACY_ADMIN_COOKIE_NAME)
    if not token:
        return False
    conn = connect_db()
    try:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT 1 FROM legacy_admin_sessions "
            "WHERE token_hash = ? AND revoked_at IS NULL AND expires_at > ?",
            (
                hash_session_token(token),
                datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
            ),
        )
        return cursor.fetchone() is not None
    finally:
        conn.close()


def authorize_file_access(
    request: Request,
    file_row: dict,
    x_auth: str = "",
    share_token: str | None = None,
) -> bool:
    try:
        expires = int(request.query_params.get("thumbnail_expires", ""))
    except ValueError:
        expires = 0
    thumbnail_signature = request.query_params.get("thumbnail_signature", "")
    if expires >= int(time.time()) and expires <= int(time.time()) + 60:
        expected_signature = hmac.new(
            THUMBNAIL_ACCESS_SECRET,
            f"{file_row['message_id']}:{expires}".encode("ascii"),
            hashlib.sha256,
        ).hexdigest()
        if thumbnail_signature and secrets.compare_digest(
            expected_signature, thumbnail_signature
        ):
            return True
    stored_share_token = file_row.get("share_token")
    if share_token and stored_share_token and secrets.compare_digest(
        str(stored_share_token), share_token
    ):
        return False
    if not x_auth and has_legacy_admin_session(request):
        return True
    if x_auth:
        verify_auth(x_auth)
        return True

    user = get_authenticated_user_context(request)
    if user["role"] in {"admin", "super_admin"}:
        return True
    if user["role"] == "guest":
        raise HTTPException(status_code=403, detail="Guest sessions cannot access drive files.")
    if user["role"] != "user":
        raise HTTPException(status_code=403, detail="This account cannot access drive files.")
    if file_row.get("owner_user_id") != user["_internal_id"]:
        raise HTTPException(status_code=404, detail="File not found.")
    return True


def encrypt_vault_metadata(metadata: dict) -> bytes:
    if VAULT_KEY is None:
        raise HTTPException(status_code=503, detail="Private Vault is not configured.")
    nonce = secrets.token_bytes(12)
    plaintext = json.dumps(metadata, separators=(",", ":"), default=str).encode("utf-8")
    return nonce + AESGCM(VAULT_KEY).encrypt(
        nonce, plaintext, str(CHANNEL_ID).encode("ascii")
    )


def vault_message_ref(message_id: int) -> str:
    if VAULT_KEY is None:
        raise HTTPException(status_code=503, detail="Private Vault is not configured.")
    reference = f"{CHANNEL_ID}:{int(message_id)}".encode("ascii")
    return hmac.new(VAULT_KEY, reference, hashlib.sha256).hexdigest()


def decrypt_vault_metadata(ciphertext: bytes) -> dict:
    if VAULT_KEY is None:
        raise HTTPException(status_code=503, detail="Private Vault is not configured.")
    try:
        raw = bytes(ciphertext)
        nonce, encrypted = raw[:12], raw[12:]
        return json.loads(
            AESGCM(VAULT_KEY).decrypt(
                nonce, encrypted, str(CHANNEL_ID).encode("ascii")
            ).decode("utf-8")
        )
    except Exception as exc:
        print(f"[vault] Metadata decryption failed: {type(exc).__name__}")
        raise HTTPException(
            status_code=500,
            detail="Vault metadata could not be decrypted. Check that VAULT_SECRET has not changed.",
        ) from None


def require_vault_session(request: Request) -> str:
    token = request.cookies.get("darzdrive_vault")
    expires_at = vault_sessions.get(token or "")
    if not token or not expires_at or expires_at <= time.time():
        if token:
            vault_sessions.pop(token, None)
        raise HTTPException(status_code=401, detail="Unlock the Private Vault to continue.")
    vault_sessions[token] = time.time() + 12 * 60 * 60
    return token


@app.get("/api/vault/status")
async def get_vault_status(request: Request):
    token = request.cookies.get("darzdrive_vault", "")
    expires_at = vault_sessions.get(token)
    unlocked = bool(expires_at and expires_at > time.time())
    if token and not unlocked:
        vault_sessions.pop(token, None)
    return JSONResponse(
        {"configured": VAULT_KEY is not None, "unlocked": unlocked},
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/vault/unlock")
async def unlock_vault(request: Request):
    if not VAULT_SECRET:
        raise HTTPException(
            status_code=503,
            detail="Set VAULT_SECRET in the server environment to enable the Private Vault.",
        )
    client_ip = request.client.host if request.client else "unknown"
    now = time.time()
    attempts = [timestamp for timestamp in vault_unlock_attempts.get(client_ip, []) if now - timestamp < 60]
    vault_unlock_attempts[client_ip] = attempts
    if len(attempts) >= 5:
        raise HTTPException(status_code=429, detail="Too many unlock attempts. Try again in a minute.")

    payload = await request.json()
    secret = payload.get("secret") if isinstance(payload, dict) else None
    if not isinstance(secret, str) or not secrets.compare_digest(secret, VAULT_SECRET):
        attempts.append(now)
        vault_unlock_attempts[client_ip] = attempts
        raise HTTPException(status_code=401, detail="The vault key is incorrect.")

    vault_unlock_attempts.pop(client_ip, None)
    token = secrets.token_urlsafe(32)
    vault_sessions[token] = now + 12 * 60 * 60
    response = JSONResponse(
        {"status": "unlocked"},
        headers={"Cache-Control": "no-store"},
    )
    response.set_cookie(
        "darzdrive_vault",
        token,
        max_age=12 * 60 * 60,
        httponly=True,
        secure=VAULT_COOKIE_SECURE,
        samesite="strict",
        path="/",
    )
    return response


@app.post("/api/vault/lock")
async def lock_vault(request: Request):
    token = request.cookies.get("darzdrive_vault")
    if token:
        vault_sessions.pop(token, None)
    response = JSONResponse(
        {"status": "locked"},
        headers={"Cache-Control": "no-store"},
    )
    response.delete_cookie(
        "darzdrive_vault",
        httponly=True,
        secure=VAULT_COOKIE_SECURE,
        samesite="strict",
        path="/",
    )
    return response


@app.get("/api/vault/files")
async def list_vault_files(request: Request):
    require_vault_session(request)
    conn = connect_db()
    try:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT vault_id, encrypted_metadata FROM vault_items "
            "WHERE channel_id = ?",
            (CHANNEL_ID,),
        )
        files = []
        for row in cursor.fetchall():
            metadata = decrypt_vault_metadata(row["encrypted_metadata"])
            files.append({"vault_id": row["vault_id"], **metadata})
        files.sort(key=lambda item: item.get("created_at") or "", reverse=True)
        return JSONResponse(
            {"files": files},
            headers={"Cache-Control": "no-store"},
        )
    finally:
        conn.close()


@app.post("/api/vault/files/{file_id}")
async def move_file_to_vault(
    file_id: str,
    request: Request,
    x_auth: str = Header(""),
):
    verify_auth(x_auth)
    require_vault_session(request)
    conn = connect_db()
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT message_id, name, size, mime_type, folder, share_token, caption,
                   channel_id, file_unique_id, telegram_deleted, is_favorite,
                   folder_override, duration, created_at, user_id, file_id
            FROM files WHERE file_id = ? AND channel_id = ?
            """,
            (file_id, CHANNEL_ID),
        )
        row = cursor.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="File not found.")
        if row["telegram_deleted"]:
            raise HTTPException(status_code=409, detail="A deleted Telegram file cannot be vaulted.")
        metadata = dict(row)
        vault_id = secrets.token_urlsafe(18)
        encrypted = encrypt_vault_metadata(metadata)
        cursor.execute(
            "SELECT key_check FROM vault_config WHERE channel_id = ?",
            (CHANNEL_ID,),
        )
        key_config = cursor.fetchone()
        if key_config and not secrets.compare_digest(
            key_config["key_check"], vault_key_check(VAULT_KEY)
        ):
            raise HTTPException(
                status_code=503,
                detail="Vault key configuration does not match the stored metadata.",
            )
        if not key_config:
            cursor.execute(
                "INSERT INTO vault_config (channel_id, key_check) VALUES (?, ?)",
                (CHANNEL_ID, vault_key_check(VAULT_KEY)),
            )
        cursor.execute(
            """
            INSERT INTO vault_items (vault_id, channel_id, message_ref, encrypted_metadata)
            VALUES (?, ?, ?, ?)
            """,
            (
                vault_id,
                CHANNEL_ID,
                vault_message_ref(metadata["message_id"]),
                encrypted,
            ),
        )
        cursor.execute(
            "DELETE FROM files WHERE id = ? AND channel_id = ?",
            (file_id, CHANNEL_ID),
        )
        conn.commit()
        thumb_path = os.path.join(THUMB_DIR, f"{metadata['message_id']}.jpg")
        if os.path.exists(thumb_path):
            os.remove(thumb_path)
        return {"status": "ok", "vault_id": vault_id}
    finally:
        conn.close()


@app.post("/api/vault/files/{vault_id}/restore")
async def restore_file_from_vault(
    vault_id: str,
    request: Request,
    x_auth: str = Header(""),
):
    verify_auth(x_auth)
    require_vault_session(request)
    conn = connect_db()
    try:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT encrypted_metadata FROM vault_items "
            "WHERE vault_id = ? AND channel_id = ?",
            (vault_id, CHANNEL_ID),
        )
        row = cursor.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Vault item not found.")
        metadata = decrypt_vault_metadata(row["encrypted_metadata"])
        cursor.execute(
            """
            INSERT INTO files
                (message_id, name, size, mime_type, folder, share_token, caption,
                 channel_id, file_unique_id, telegram_deleted, is_favorite,
                 folder_override, duration, created_at, user_id, file_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(channel_id, message_id) DO NOTHING
            """,
            (
                metadata["message_id"],
                metadata["name"],
                metadata["size"],
                metadata["mime_type"],
                metadata["folder"],
                metadata["share_token"],
                metadata["caption"],
                CHANNEL_ID,
                metadata["file_unique_id"],
                int(bool(metadata.get("telegram_deleted"))),
                metadata["is_favorite"],
                metadata["folder_override"],
                metadata["duration"],
                metadata["created_at"],
                metadata["user_id"],
                metadata.get("file_id") or allocate_file_id(cursor),
            ),
        )
        if cursor.rowcount == 0:
            raise HTTPException(
                status_code=409,
                detail="A file with this Telegram message ID already exists outside the vault.",
            )
        cursor.execute(
            "DELETE FROM vault_items WHERE vault_id = ? AND channel_id = ?",
            (vault_id, CHANNEL_ID),
        )
        conn.commit()
        return {"status": "ok"}
    finally:
        conn.close()


@app.api_route("/api/vault/thumb/{vault_id}", methods=["GET", "HEAD"])
async def get_vault_thumbnail(vault_id: str, request: Request):
    require_vault_session(request)
    conn = connect_db()
    try:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT encrypted_metadata FROM vault_items "
            "WHERE vault_id = ? AND channel_id = ?",
            (vault_id, CHANNEL_ID),
        )
        row = cursor.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Vault item not found.")
        metadata = decrypt_vault_metadata(row["encrypted_metadata"])
    finally:
        conn.close()
    if metadata.get("telegram_deleted"):
        raise HTTPException(status_code=404, detail="Media has been deleted from Telegram.")
    thumb_path = await get_or_create_thumbnail(int(metadata["message_id"]))
    if not thumb_path or not os.path.exists(thumb_path):
        raise HTTPException(status_code=404, detail="Thumbnail not available.")
    return FileResponse(
        thumb_path,
        media_type="image/jpeg",
        headers={"Cache-Control": "private, no-store"},
    )


@app.api_route("/api/vault/stream/{vault_id}", methods=["GET", "HEAD"])
async def stream_vault_file(vault_id: str, request: Request, dl: int = 0):
    require_vault_session(request)
    conn = connect_db()
    try:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT encrypted_metadata FROM vault_items "
            "WHERE vault_id = ? AND channel_id = ?",
            (vault_id, CHANNEL_ID),
        )
        row = cursor.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Vault item not found.")
        metadata = decrypt_vault_metadata(row["encrypted_metadata"])
    finally:
        conn.close()
    if metadata.get("telegram_deleted"):
        raise HTTPException(status_code=404, detail="Media has been deleted from Telegram.")
    return await stream_telegram_media(
        int(metadata["message_id"]),
        request,
        str(metadata["name"]),
        dl,
        {**metadata, "_private": True},
    )


SYNC_PAGE_SIZE = 100
sync_start_lock = asyncio.Lock()
sync_run_lock = asyncio.Lock()
sync_state = {
    "running": False,
    "status": "idle",
    "scanned": 0,
    "imported": 0,
    "skipped": 0,
    "failed": 0,
    "missing": 0,
    "current_message_id": None,
    "last_message_id": 0,
    "last_success_at": None,
    "error": None,
}

def sync_error_detail(error: Exception) -> str:
    error_name = type(error).__name__
    if error_name in {
        "ChannelPrivate", "ChatAdminRequired", "PeerIdInvalid",
        "ChannelInvalid", "ChatIdInvalid", "UserNotParticipant",
        "UserBannedInChannel",
    }:
        return (
            "Telegram denied access to the configured channel history. Confirm "
            "CHANNEL_ID is the channel's numeric -100… ID and the bot is a channel "
            "administrator with permission to read posts."
        )
    if error_name in {"AuthKeyUnregistered", "Unauthorized", "SessionRevoked"}:
        return "The Telegram bot session is no longer authorized; reconnect the bot."

    message = str(error).strip() or error_name
    for secret in (
        BOT_TOKEN,
        API_HASH,
        ADMIN_PASS,
        VAULT_SECRET,
        os.getenv("TURSO_AUTH_TOKEN", ""),
        os.getenv("TURSO_DATABASE_URL", ""),
    ):
        if secret:
            message = message.replace(secret, "[redacted]")
    return f"{error_name}: {message[:500]}"


def record_channel_update_error(error: Exception) -> None:
    detail = sync_error_detail(error)
    sync_state["status"] = "failed"
    sync_state["error"] = detail
    sync_state["failed"] += 1
    try:
        conn = connect_db()
        try:
            cursor = conn.cursor()
            cursor.execute(
                """
                INSERT INTO channel_sync_state (channel_id, last_message_id, last_error)
                VALUES (?, ?, ?)
                ON CONFLICT(channel_id) DO UPDATE SET last_error = excluded.last_error
                """,
                (CHANNEL_ID, sync_state["last_message_id"], detail),
            )
            conn.commit()
        finally:
            conn.close()
    except Exception as db_error:
        print(
            "[channel_sync] Unable to persist channel-update error: "
            f"{sync_error_detail(db_error)}"
        )


def save_channel_message(cursor, message: Message) -> bool:
    metadata = channel_message_file(message)
    if metadata is None:
        return False
    vault_row = None
    if VAULT_KEY is not None:
        cursor.execute(
            "SELECT vault_id, encrypted_metadata FROM vault_items "
            "WHERE channel_id = ? AND message_ref = ?",
            (CHANNEL_ID, vault_message_ref(metadata["message_id"])),
        )
        vault_row = cursor.fetchone()
    if vault_row:
        vault_metadata = decrypt_vault_metadata(vault_row["encrypted_metadata"])
        vault_metadata.update({
            "name": metadata["name"],
            "size": metadata["size"],
            "mime_type": metadata["mime_type"],
            "folder": metadata["folder"],
            "caption": metadata["caption"],
            "file_unique_id": metadata["file_unique_id"],
            "duration": metadata["duration"],
            "created_at": metadata["created_at"],
            "telegram_deleted": False,
        })
        cursor.execute(
            "UPDATE vault_items SET encrypted_metadata = ? WHERE vault_id = ?",
            (encrypt_vault_metadata(vault_metadata), vault_row["vault_id"]),
        )
        return False
    cursor.execute(
        "SELECT 1 FROM files WHERE channel_id = ? AND message_id = ?",
        (CHANNEL_ID, metadata["message_id"]),
    )
    is_new_message = cursor.fetchone() is None
    cursor.execute(
        """
        INSERT INTO files
            (message_id, name, size, mime_type, folder, caption, channel_id,
             created_at, file_unique_id, duration, telegram_deleted, file_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, COALESCE(?, CURRENT_TIMESTAMP), ?, ?, 0, ?)
        ON CONFLICT(channel_id, message_id) DO UPDATE SET
            name = excluded.name,
            size = excluded.size,
            mime_type = excluded.mime_type,
            folder = CASE WHEN files.folder_override = 1
                THEN files.folder ELSE excluded.folder END,
            caption = excluded.caption,
            file_unique_id = COALESCE(excluded.file_unique_id, files.file_unique_id),
            duration = excluded.duration,
            telegram_deleted = 0
        """,
        (
            metadata["message_id"],
            metadata["name"],
            metadata["size"],
            metadata["mime_type"],
            metadata["folder"],
            metadata["caption"],
            CHANNEL_ID,
            metadata["created_at"],
            metadata["file_unique_id"],
            metadata["duration"],
            allocate_file_id(cursor),
        ),
    )
    return is_new_message


def update_sync_checkpoint(cursor, message_id: int) -> None:
    cursor.execute(
        """
        INSERT INTO channel_sync_state (channel_id, last_message_id)
        VALUES (?, ?)
        ON CONFLICT(channel_id) DO UPDATE SET
            last_message_id = MAX(channel_sync_state.last_message_id, excluded.last_message_id)
        """,
        (CHANNEL_ID, message_id),
    )


async def persist_live_channel_message(message: Message) -> None:
    if not getattr(getattr(message, "chat", None), "id", None) == CHANNEL_ID:
        return
    conn = connect_db()
    try:
        cursor = conn.cursor()
        indexed = save_channel_message(cursor, message)
        if indexed:
            update_sync_checkpoint(cursor, int(message.id))
        conn.commit()
        if not indexed:
            return
        media = channel_message_file(message)
        if media and (
            media["mime_type"].startswith("video/")
            or media["mime_type"].startswith("image/")
        ):
            asyncio.create_task(get_or_create_thumbnail(int(message.id)))
    finally:
        conn.close()


@bot.on_message(filters.chat(CHANNEL_ID) & filters.media)
async def index_new_channel_media(_client: Client, message: Message):
    try:
        await persist_live_channel_message(message)
    except Exception as exc:
        print(f"[channel_sync] Live message {message.id} failed: {sync_error_detail(exc)}")
        record_channel_update_error(exc)


@bot.on_edited_message(filters.chat(CHANNEL_ID))
async def update_edited_channel_media(_client: Client, message: Message):
    try:
        await persist_live_channel_message(message)
    except Exception as exc:
        print(f"[channel_sync] Edited message {message.id} failed: {sync_error_detail(exc)}")
        record_channel_update_error(exc)


async def synchronize_channel_history(full_scan: bool = False):
    async with sync_run_lock:
        await _synchronize_channel_history(full_scan)


async def _synchronize_channel_history(full_scan: bool = False):
    sync_state.update({
        "running": True,
        "status": "running",
        "scanned": 0,
        "imported": 0,
        "skipped": 0,
        "failed": 0,
        "missing": 0,
        "current_message_id": None,
        "error": None,
    })
    history_max_id = None
    seen_message_ids: set[int] = set()
    history_scan_complete = False
    try:
        channel = await bot.get_chat(CHANNEL_ID)
        if channel is None:
            raise RuntimeError(
                "Telegram returned no channel for CHANNEL_ID; verify the numeric channel ID."
            )
        bot_identity = await bot.get_me()
        membership = await bot.get_chat_member(CHANNEL_ID, bot_identity.id)
        bot_role = str(getattr(membership.status, "value", membership.status)).lower()
        if bot_role.endswith(("left", "kicked")):
            raise RuntimeError(
                "The connected bot is not a member of CHANNEL_ID. Add it as a channel administrator."
            )
        if not bot_role.endswith(("administrator", "creator")):
            print(
                "[channel_sync] Bot can access the channel but is not an administrator; "
                "channel-post updates and uploads may be unavailable."
            )
        conn = connect_db()
        try:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT last_message_id, last_success_at FROM channel_sync_state "
                "WHERE channel_id = ?",
                (CHANNEL_ID,),
            )
            checkpoint = cursor.fetchone()
            last_message_id = int(checkpoint["last_message_id"]) if checkpoint else 0
            previous_sync = checkpoint["last_success_at"] if checkpoint else None
            if previous_sync is None:
                full_scan = True
            starting_checkpoint = 0 if full_scan else last_message_id
            sync_state["last_message_id"] = last_message_id
            sync_state["last_success_at"] = previous_sync
        finally:
            conn.close()

        if full_scan:
            last_message_id = 0

        while True:
            for attempt in range(4):
                try:
                    page = [
                        message
                        async for message in bot.get_chat_history(
                            CHANNEL_ID,
                            limit=SYNC_PAGE_SIZE,
                            max_id=history_max_id or 0,
                        )
                    ]
                    break
                except FloodWait as exc:
                    if attempt == 3:
                        raise
                    wait_seconds = int(getattr(exc, "value", 1) or 1)
                    print(
                        f"[channel_sync] Telegram FloodWait; retrying after {wait_seconds}s"
                    )
                    await asyncio.sleep(wait_seconds + 1)
            if not page:
                history_scan_complete = True
                break

            oldest_id = min(int(message.id) for message in page)
            new_messages = [
                message for message in page
                if full_scan or int(message.id) > starting_checkpoint
            ]
            if not new_messages:
                history_scan_complete = True
                break

            page_imported = 0
            page_skipped = 0
            page_failed = 0
            conn = connect_db()
            try:
                cursor = conn.cursor()
                try:
                    for message in new_messages:
                        sync_state["scanned"] += 1
                        sync_state["current_message_id"] = int(message.id)
                        message_id = int(message.id)
                        if full_scan:
                            seen_message_ids.add(message_id)
                        if save_channel_message(cursor, message):
                            page_imported += 1
                            metadata = channel_message_file(message)
                            if metadata and (
                                metadata["mime_type"].startswith("video/")
                                or metadata["mime_type"].startswith("image/")
                            ):
                                asyncio.create_task(get_or_create_thumbnail(message_id))
                        else:
                            page_skipped += 1
                    if page_failed:
                        conn.rollback()
                    else:
                        newest_id = max(int(message.id) for message in new_messages)
                        update_sync_checkpoint(cursor, newest_id)
                        conn.commit()
                        last_message_id = max(last_message_id, newest_id)
                        sync_state["last_message_id"] = last_message_id
                except Exception as exc:
                    page_failed += 1
                    sync_state["error"] = sync_error_detail(exc)
                    conn.rollback()
            finally:
                conn.close()

            sync_state["imported"] += page_imported
            sync_state["skipped"] += page_skipped
            sync_state["failed"] += page_failed
            if page_failed:
                sync_state["status"] = "failed"
                if not sync_state["error"]:
                    sync_state["error"] = (
                        "One or more channel messages could not be indexed; "
                        "the checkpoint was not advanced."
                    )
                break
            if not full_scan and oldest_id <= starting_checkpoint:
                history_scan_complete = True
                break
            if len(page) < SYNC_PAGE_SIZE:
                history_scan_complete = True
                break
            if history_max_id is not None and oldest_id > history_max_id:
                sync_state["status"] = "failed"
                sync_state["error"] = (
                    "Channel history pagination stopped advancing; sync was stopped "
                    "to avoid skipping channel messages."
                )
                break
            if oldest_id <= 1:
                history_scan_complete = True
                break
            history_max_id = oldest_id - 1

        if full_scan and history_scan_complete and sync_state["failed"] == 0:
            conn = connect_db()
            try:
                cursor = conn.cursor()
                cursor.execute(
                    "SELECT message_id FROM files WHERE channel_id = ?",
                    (CHANNEL_ID,),
                )
                missing_count = 0
                for (message_id,) in cursor.fetchall():
                    if int(message_id) not in seen_message_ids:
                        cursor.execute(
                            """
                            UPDATE files SET telegram_deleted = 1
                            WHERE channel_id = ? AND message_id = ?
                                AND telegram_deleted = 0
                            """,
                            (CHANNEL_ID, message_id),
                        )
                        missing_count += max(cursor.rowcount, 0)
                cursor.execute(
                    "SELECT vault_id, encrypted_metadata FROM vault_items "
                    "WHERE channel_id = ?",
                    (CHANNEL_ID,),
                )
                for vault_row in cursor.fetchall():
                    metadata = decrypt_vault_metadata(vault_row["encrypted_metadata"])
                    if (
                        int(metadata["message_id"]) not in seen_message_ids
                        and not metadata.get("telegram_deleted")
                    ):
                        metadata["telegram_deleted"] = True
                        cursor.execute(
                            "UPDATE vault_items SET encrypted_metadata = ? "
                            "WHERE vault_id = ?",
                            (
                                encrypt_vault_metadata(metadata),
                                vault_row["vault_id"],
                            ),
                        )
                        missing_count += 1
                conn.commit()
                sync_state["missing"] = missing_count
            finally:
                conn.close()

        if sync_state["status"] != "failed":
            conn = connect_db()
            try:
                conn.cursor().execute(
                    "UPDATE channel_sync_state SET last_success_at = CURRENT_TIMESTAMP, "
                    "last_error = NULL WHERE channel_id = ?",
                    (CHANNEL_ID,),
                )
                conn.commit()
            finally:
                conn.close()
            sync_state["last_success_at"] = "just now"
            sync_state["status"] = "completed"
    except Exception as exc:
        sync_state["status"] = "failed"
        sync_state["error"] = sync_error_detail(exc)
        try:
            conn = connect_db()
            try:
                cursor = conn.cursor()
                cursor.execute(
                    """
                    INSERT INTO channel_sync_state (channel_id, last_message_id, last_error)
                    VALUES (?, ?, ?)
                    ON CONFLICT(channel_id) DO UPDATE SET last_error = excluded.last_error
                    """,
                    (CHANNEL_ID, sync_state["last_message_id"], sync_state["error"]),
                )
                conn.commit()
            finally:
                conn.close()
        except Exception as db_exc:
            print(f"[channel_sync] Could not persist sync error: {sync_error_detail(db_exc)}")
        print(f"[channel_sync] Sync failed: {sync_state['error']}")
    finally:
        sync_state["running"] = False

@app.post("/api/sync")
async def start_channel_sync(full_scan: bool = False, x_auth: str = Header("")):
    verify_auth(x_auth)
    if CHANNEL_ID == 0:
        raise HTTPException(status_code=503, detail="CHANNEL_ID is not configured")
    async with sync_start_lock:
        if sync_state["running"]:
            return dict(sync_state)
        sync_state.update({
            "running": True,
            "status": "running",
            "scanned": 0,
            "imported": 0,
            "skipped": 0,
            "failed": 0,
            "missing": 0,
            "current_message_id": None,
            "error": None,
        })
        asyncio.create_task(synchronize_channel_history(full_scan=full_scan))
        return dict(sync_state)

@app.get("/api/sync/status")
async def get_channel_sync_status(x_auth: str = Header("")):
    verify_auth(x_auth)
    status = dict(sync_state)
    if not status["running"]:
        conn = connect_db()
        try:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT last_message_id, last_success_at, last_error "
                "FROM channel_sync_state WHERE channel_id = ?",
                (CHANNEL_ID,),
            )
            row = cursor.fetchone()
            if row:
                status["last_message_id"] = int(row["last_message_id"] or 0)
                status["last_success_at"] = row["last_success_at"]
                if row["last_error"] and not status["error"]:
                    status["error"] = row["last_error"]
                    if status["status"] in {"idle", "completed"}:
                        status["status"] = "failed"
        finally:
            conn.close()
    return status

@app.api_route("/api/files", methods=["GET", "HEAD"])
async def list_files(
    request: Request,
    response: Response,
    folder: str = "/",
    all_files: bool = False,
    x_auth: str = Header(""),
):
    response.headers["Cache-Control"] = "private, no-store"
    access = get_drive_access(request, x_auth)
    if not CHANNEL_ID:
        raise HTTPException(status_code=503, detail="CHANNEL_ID is not configured.")
    conn = connect_db()
    try:
        c = conn.cursor()
        owner_sql = "" if access["admin"] else " AND f.owner_user_id = ?"
        owner_params = () if access["admin"] else (access["owner_user_id"],)
        duplicate_owner_sql = (
            "" if access["admin"] else " AND dup.owner_user_id = f.owner_user_id"
        )
        file_query = """
        SELECT f.*,
            (SELECT COUNT(*) FROM files dup
             WHERE dup.channel_id = f.channel_id
                 AND dup.file_unique_id = f.file_unique_id
                 AND dup.telegram_deleted = 0""" + duplicate_owner_sql + """) AS duplicate_count
        FROM files f
        WHERE f.channel_id = ?
        """ + owner_sql
        if all_files or folder in ("all", "*"):
            c.execute(file_query + " ORDER BY f.id DESC", (CHANNEL_ID, *owner_params))
        else:
            c.execute(
                file_query + " AND f.folder = ? ORDER BY f.id DESC",
                (CHANNEL_ID, *owner_params, folder),
            )
        rows = [serialize_file_row(r) for r in c.fetchall()]

        if access["admin"]:
            c.execute("""
        SELECT DISTINCT folder FROM (
            SELECT folder FROM files WHERE channel_id = ?
            UNION
            SELECT path as folder FROM folders WHERE channel_id = ?
        ) WHERE folder IS NOT NULL ORDER BY folder ASC
        """, (CHANNEL_ID, CHANNEL_ID))
        else:
            c.execute(
                "SELECT DISTINCT folder FROM files WHERE channel_id = ? "
                "AND owner_user_id = ? AND folder IS NOT NULL ORDER BY folder ASC",
                (CHANNEL_ID, access["owner_user_id"]),
            )
        all_folders = [r["folder"] for r in c.fetchall()]
        if "/" not in all_folders:
            all_folders.insert(0, "/")

        subfolders = set()
        norm_folder = folder.rstrip("/") + "/"
        for f in all_folders:
            if f.startswith(norm_folder) and f != folder:
                rel = f[len(norm_folder):]
                first_part = rel.split("/")[0]
                if first_part:
                    subfolders.add(norm_folder + first_part)

        c.execute(
            "SELECT folder, name, size, mime_type, file_unique_id "
            "FROM files WHERE channel_id = ? AND telegram_deleted = 0"
            + ("" if access["admin"] else " AND owner_user_id = ?"),
            (CHANNEL_ID,) if access["admin"] else (CHANNEL_ID, access["owner_user_id"]),
        )
        category_stats = {}
        folder_stats = {}
        fingerprint_counts = {}
        total_files = 0
        total_size = 0
        for metadata in c.fetchall():
            file_data = dict(metadata)
            size = int(file_data["size"] or 0)
            total_files += 1
            total_size += size
            category = file_category(file_data["mime_type"], file_data["name"])
            category_stats.setdefault(category, {"category": category, "count": 0, "size": 0})
            category_stats[category]["count"] += 1
            category_stats[category]["size"] += size
            path = file_data["folder"] or "/"
            folder_stats.setdefault(path, {"path": path, "count": 0, "size": 0})
            folder_stats[path]["count"] += 1
            folder_stats[path]["size"] += size
            fingerprint = file_data["file_unique_id"]
            if fingerprint:
                fingerprint_counts[fingerprint] = fingerprint_counts.get(fingerprint, 0) + 1

        c.execute(
            "SELECT COUNT(*) AS missing_files FROM files "
            "WHERE channel_id = ? AND telegram_deleted = 1"
            + ("" if access["admin"] else " AND owner_user_id = ?"),
            (CHANNEL_ID,) if access["admin"] else (CHANNEL_ID, access["owner_user_id"]),
        )
        missing_files = int(c.fetchone()["missing_files"])
        duplicate_files = sum(count - 1 for count in fingerprint_counts.values() if count > 1)
        stats = {
            "total_files": total_files,
            "total_size": total_size,
            "missing_files": missing_files,
            "duplicate_files": duplicate_files,
        }

        sorted_subfolders = sorted(list(subfolders))
        subfolders_meta = []
        for sf in sorted_subfolders:
            subfolders_meta.append({
                "path": sf,
                "name": sf.split("/")[-1],
            })

        return {
            "files": rows,
            "folders": all_folders,
            "subfolders": sorted_subfolders,
            "subfolders_meta": subfolders_meta,
            "stats": stats,
            "category_stats": sorted(category_stats.values(), key=lambda item: item["category"]),
            "folder_stats": sorted(
                folder_stats.values(), key=lambda item: (-item["size"], item["path"])
            ),
            "base_path": folder,
            "folder_name": folder.split("/")[-1] if folder != "/" else "My Drive"
        }
    finally:
        conn.close()


@app.patch("/api/files/{file_id}/favorite")
async def set_file_favorite(file_id: str, request: Request, x_auth: str = Header("")):
    verify_auth(x_auth)
    payload = await request.json()
    favorite = payload.get("favorite")
    if not isinstance(favorite, bool):
        raise HTTPException(status_code=400, detail="favorite must be true or false.")
    conn = connect_db()
    try:
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE files SET is_favorite = ? WHERE file_id = ? AND channel_id = ?",
            (int(favorite), file_id, CHANNEL_ID),
        )
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail="File not found.")
        conn.commit()
    finally:
        conn.close()
    return {"status": "ok", "favorite": favorite}


@app.post("/api/files/bulk-move")
async def bulk_move_files(request: Request, x_auth: str = Header("")):
    verify_auth(x_auth)
    payload = await request.json()
    file_ids = payload.get("ids")
    if (
        not isinstance(file_ids, list)
        or not file_ids
        or len(file_ids) > 500
        or any(
            not isinstance(file_id, str)
            or not re.fullmatch(r"[A-Z0-9]{20}", file_id)
            for file_id in file_ids
        )
    ):
        raise HTTPException(status_code=400, detail="Provide between 1 and 500 file IDs.")
    destination = normalize_folder_path(payload.get("folder", "/"))

    conn = connect_db()
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT 1 FROM folders WHERE path = ? AND channel_id = ?
            UNION
            SELECT 1 FROM files WHERE folder = ? AND channel_id = ? LIMIT 1
            """,
            (destination, CHANNEL_ID, destination, CHANNEL_ID),
        )
        if destination != "/" and not cursor.fetchone():
            raise HTTPException(status_code=404, detail="Destination folder not found.")
        placeholders = ",".join("?" for _ in file_ids)
        cursor.execute(
            f"UPDATE files SET folder = ?, folder_override = 1 WHERE channel_id = ? "
            f"AND file_id IN ({placeholders}) AND telegram_deleted = 0",
            (destination, CHANNEL_ID, *file_ids),
        )
        moved = cursor.rowcount
        conn.commit()
    finally:
        conn.close()
    return {"status": "ok", "moved": moved, "folder": destination}


@app.get("/api/folders/share-token")
async def get_folder_token_api(path: str = "/", x_auth: str = Header("")):
    verify_auth(x_auth)
    token = get_folder_share_token(path)
    return {"path": path, "share_token": token, "share_url": f"/share/{token}"}

@app.post("/api/folders/share-token/regenerate")
async def regenerate_folder_token_api(request: Request, x_auth: str = Header("")):
    verify_auth(x_auth)
    data = await request.json()
    path = data.get("path", "/").rstrip("/") or "/"
    new_token = secrets.token_urlsafe(14)
    conn = connect_db()
    c = conn.cursor()
    c.execute("INSERT INTO folders (path, share_token) VALUES (?, ?) ON CONFLICT(path) DO UPDATE SET share_token = ?", (path, new_token, new_token))
    conn.commit()
    conn.close()
    return {"path": path, "share_token": new_token, "share_url": f"/share/{new_token}"}

@app.api_route("/api/share/{token}", methods=["GET", "HEAD"])
async def get_shared_folder_files(token: str, subfolder: str = "", all_files: bool = False):
    conn = connect_db()
    c = conn.cursor()
    c.execute(
        "SELECT path FROM folders WHERE share_token = ? AND channel_id = ?",
        (token, CHANNEL_ID),
    )
    row = c.fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="Shared folder not found or link has expired")

    base_path = row["path"].rstrip("/") or "/"

    # Determine target directory
    if subfolder and subfolder.strip():
        clean_sub = subfolder.strip().rstrip("/") or "/"
        if clean_sub == base_path or clean_sub.startswith(base_path.rstrip("/") + "/"):
            target_folder = clean_sub
        else:
            target_folder = base_path
    else:
        target_folder = base_path

    # Files query
    if all_files:
        if base_path == "/":
            c.execute(
                "SELECT * FROM files WHERE channel_id = ? ORDER BY id DESC",
                (CHANNEL_ID,),
            )
        else:
            c.execute(
                "SELECT * FROM files WHERE channel_id = ? AND "
                "(folder = ? OR folder LIKE ?) ORDER BY id DESC",
                (CHANNEL_ID, base_path, base_path.rstrip("/") + "/%"),
            )
    else:
        c.execute(
            "SELECT * FROM files WHERE channel_id = ? AND folder = ? ORDER BY id DESC",
            (CHANNEL_ID, target_folder),
        )
    
    files = [serialize_file_row(r) for r in c.fetchall()]

    # Extract all folders under base_path to build subfolders list
    if base_path == "/":
        c.execute(
            "SELECT DISTINCT folder FROM files WHERE channel_id = ?",
            (CHANNEL_ID,),
        )
    else:
        c.execute(
            "SELECT DISTINCT folder FROM files WHERE channel_id = ? AND "
            "(folder = ? OR folder LIKE ?)",
            (CHANNEL_ID, base_path, base_path.rstrip("/") + "/%"),
        )
    existing_folders = [r["folder"] for r in c.fetchall()]

    # Also folders table
    if base_path == "/":
        c.execute(
            "SELECT path FROM folders WHERE channel_id = ?",
            (CHANNEL_ID,),
        )
    else:
        c.execute(
            "SELECT path FROM folders WHERE channel_id = ? AND "
            "(path = ? OR path LIKE ?)",
            (CHANNEL_ID, base_path, base_path.rstrip("/") + "/%"),
        )
    for r in c.fetchall():
        if r["path"] not in existing_folders:
            existing_folders.append(r["path"])

    # Compute immediate subfolders relative to target_folder
    subfolders = set()
    norm_target = target_folder.rstrip("/") + "/"
    for f in existing_folders:
        if f.startswith(norm_target) and f != target_folder:
            rel = f[len(norm_target):]
            first_part = rel.split("/")[0]
            if first_part:
                subfolders.add(norm_target + first_part)

    # Calculate folder stats
    if base_path == "/":
        c.execute(
            "SELECT COUNT(*) as total_files, COALESCE(SUM(size), 0) as total_size "
            "FROM files WHERE channel_id = ?",
            (CHANNEL_ID,),
        )
    else:
        c.execute(
            "SELECT COUNT(*) as total_files, COALESCE(SUM(size), 0) as total_size "
            "FROM files WHERE channel_id = ? AND (folder = ? OR folder LIKE ?)",
            (CHANNEL_ID, base_path, base_path.rstrip("/") + "/%"),
        )
    stats = dict(c.fetchone())
    conn.close()

    sorted_subfolders = sorted(list(subfolders))
    subfolders_meta = []
    for sf in sorted_subfolders:
        subfolders_meta.append({
            "path": sf,
            "name": sf.split("/")[-1],
            "share_token": get_folder_share_token(sf)
        })

    folder_name = base_path.split("/")[-1] or "Root"
    return {
        "base_path": base_path,
        "folder_name": folder_name,
        "current_folder": target_folder,
        "files": files,
        "subfolders": sorted_subfolders,
        "subfolders_meta": subfolders_meta,
        "stats": stats,
        "folder_token": token
    }

@app.post("/api/folders")
async def create_folder(request: Request, x_auth: str = Header("")):
    verify_auth(x_auth)
    data = await request.json()
    path = normalize_folder_path(data.get("path", ""))
    if path == "/":
        raise HTTPException(status_code=400, detail="The root folder already exists.")
    
    conn = connect_db()
    c = conn.cursor()
    c.execute(
        """
        INSERT INTO folders (path, channel_id)
        VALUES (?, ?)
        ON CONFLICT(path) DO UPDATE SET channel_id = excluded.channel_id
        """,
        (path, CHANNEL_ID),
    )
    conn.commit()
    conn.close()
    return {"status": "ok", "path": path}

@app.delete("/api/folders")
async def delete_folder(path: str, x_auth: str = Header("")):
    verify_auth(x_auth)
    ok, msg, del_cnt = await perform_delete_folder(path)
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"status": "ok", "deleted_files": del_cnt}

@app.post("/api/upload")
async def upload_file(
    request: Request,
    file: UploadFile = File(...),
    folder: str = Form("/"),
    x_auth: str = Header("")
):
    if not x_auth:
        _check_same_origin(request)
    access = get_drive_access(request, x_auth)
    folder = normalize_folder_path(folder)
    safe_filename = os.path.basename(file.filename or "upload")
    if safe_filename in {"", ".", ".."}:
        raise HTTPException(status_code=400, detail="Invalid file name.")

    mime_type = file.content_type or mimetypes.guess_type(safe_filename)[0] or "application/octet-stream"
    share_token = secrets.token_urlsafe(12)

    temp_dir = tempfile.mkdtemp(prefix="tg_up_")
    temp_path = os.path.join(temp_dir, safe_filename)
    file_size = 0

    try:
        with open(temp_path, "wb") as buffer:
            while True:
                chunk = await file.read(4 * 1024 * 1024)
                if not chunk:
                    break
                buffer.write(chunk)
                file_size += len(chunk)

        msg = await bot.send_document(
            chat_id=CHANNEL_ID,
            document=temp_path,
            file_name=safe_filename,
            caption=f"Folder: `{folder}` | File: `{safe_filename}`"
        )
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)

    conn = connect_db()
    c = conn.cursor()
    file_id = allocate_file_id(c)
    c.execute(
        """
        INSERT INTO files
            (message_id, name, size, mime_type, folder, share_token, caption,
             channel_id, created_at, file_unique_id, file_id, owner_user_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(channel_id, message_id) DO UPDATE SET
            owner_user_id = COALESCE(files.owner_user_id, excluded.owner_user_id)
        """,
        (
            msg.id, safe_filename, file_size, mime_type, folder, share_token,
            msg.caption or "", CHANNEL_ID, msg.date.isoformat(),
            (channel_message_file(msg) or {}).get("file_unique_id"),
            file_id, access["owner_user_id"],
        )
    )
    c.execute(
        "SELECT file_id FROM files WHERE channel_id = ? AND message_id = ?",
        (CHANNEL_ID, msg.id),
    )
    file_id = c.fetchone()["file_id"]
    conn.commit()
    conn.close()

    return {"status": "ok", "file_id": file_id, "name": safe_filename, "share_token": share_token}

@app.post("/api/upload/chunk")
async def upload_chunk(
    upload_id: str = Form(...),
    chunk_index: int = Form(...),
    total_chunks: int = Form(...),
    chunk_size: int = Form(...),
    total_size: int = Form(...),
    file_name: str = Form(...),
    folder: str = Form("/"),
    chunk: UploadFile = File(...),
    x_auth: str = Header("")
):
    verify_auth(x_auth)

    clean_upload_id = re.sub(r'[^a-zA-Z0-9_\-]', '', upload_id)
    if not clean_upload_id:
        raise HTTPException(status_code=400, detail="Invalid upload_id")

    # If upload was already assembled and completed, return the cached result
    if clean_upload_id in completed_chunk_uploads:
        return completed_chunk_uploads[clean_upload_id]

    folder = normalize_folder_path(folder)
    clean_name = os.path.basename(file_name)

    base_dir = get_chunk_base_dir()
    upload_dir = os.path.join(base_dir, clean_upload_id)
    os.makedirs(upload_dir, exist_ok=True)

    part_tmp = os.path.join(upload_dir, f"part_{chunk_index:06d}.tmp")
    part_done = os.path.join(upload_dir, f"part_{chunk_index:06d}.done")

    # Write chunk if not already done
    if not (os.path.exists(part_done) and os.path.getsize(part_done) > 0):
        with open(part_tmp, "wb") as f:
            while True:
                data = await chunk.read(1024 * 1024)
                if not data:
                    break
                f.write(data)
        os.replace(part_tmp, part_done)

    done_parts = [f for f in os.listdir(upload_dir) if f.startswith("part_") and f.endswith(".done")]
    if len(done_parts) < total_chunks:
        return {
            "status": "chunk_received",
            "chunk_index": chunk_index,
            "received_chunks": len(done_parts),
            "total_chunks": total_chunks
        }

    # Final chunk received: acquire lock to assemble and stream to Telegram
    async with get_chunk_lock(clean_upload_id):
        if clean_upload_id in completed_chunk_uploads:
            return completed_chunk_uploads[clean_upload_id]

        done_parts = [f for f in os.listdir(upload_dir) if f.startswith("part_") and f.endswith(".done")]
        if len(done_parts) < total_chunks:
            return {
                "status": "chunk_received",
                "chunk_index": chunk_index,
                "received_chunks": len(done_parts),
                "total_chunks": total_chunks
            }

        assembled_path = os.path.join(upload_dir, clean_name)
        with open(assembled_path, "wb") as outfile:
            for idx in range(total_chunks):
                p = os.path.join(upload_dir, f"part_{idx:06d}.done")
                if not os.path.exists(p):
                    raise HTTPException(status_code=400, detail=f"Missing chunk {idx}")
                with open(p, "rb") as infile:
                    shutil.copyfileobj(infile, outfile, length=4 * 1024 * 1024)
                try:
                    os.remove(p)
                except OSError:
                    pass

        actual_file_size = os.path.getsize(assembled_path)
        mime_type = mimetypes.guess_type(clean_name)[0] or "application/octet-stream"
        share_token = secrets.token_urlsafe(12)

        try:
            msg = await bot.send_document(
                chat_id=CHANNEL_ID,
                document=assembled_path,
                file_name=clean_name,
                caption=f"Folder: `{folder}` | File: `{clean_name}`"
            )
        finally:
            shutil.rmtree(upload_dir, ignore_errors=True)

        conn = connect_db()
        c = conn.cursor()
        file_id = allocate_file_id(c)
        c.execute(
            """
            INSERT INTO files
                (message_id, name, size, mime_type, folder, share_token, caption,
                 channel_id, created_at, file_unique_id, file_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(channel_id, message_id) DO NOTHING
            """,
            (
                msg.id, clean_name, actual_file_size, mime_type, folder, share_token,
                msg.caption or "", CHANNEL_ID, msg.date.isoformat(),
                (channel_message_file(msg) or {}).get("file_unique_id"),
                file_id,
            )
        )
        c.execute(
            "SELECT file_id FROM files WHERE channel_id = ? AND message_id = ?",
            (CHANNEL_ID, msg.id),
        )
        file_id = c.fetchone()["file_id"]
        conn.commit()
        conn.close()

        res = {
            "status": "ok",
            "file_id": file_id,
            "name": clean_name,
            "share_token": share_token
        }
        completed_chunk_uploads[clean_upload_id] = res
        return res

@app.get("/api/upload/chunk/status")
async def get_chunk_status(upload_id: str, x_auth: str = Header("")):
    verify_auth(x_auth)
    clean_upload_id = re.sub(r'[^a-zA-Z0-9_\-]', '', upload_id)
    if clean_upload_id in completed_chunk_uploads:
        return completed_chunk_uploads[clean_upload_id]

    upload_dir = os.path.join(get_chunk_base_dir(), clean_upload_id)
    if not os.path.exists(upload_dir):
        return {"status": "not_found"}

    done_parts = [
        int(f[5:11]) for f in os.listdir(upload_dir)
        if f.startswith("part_") and f.endswith(".done") and f[5:11].isdigit()
    ]
    return {
        "status": "in_progress",
        "received_chunks": len(done_parts),
        "chunk_indices": done_parts
    }

@app.delete("/api/files/{file_id}")
async def delete_file(file_id: str, x_auth: str = Header("")):
    verify_auth(x_auth)
    conn = connect_db()
    c = conn.cursor()
    c.execute(
        "SELECT message_id, telegram_deleted FROM files "
        "WHERE file_id = ? AND channel_id = ?",
        (file_id, CHANNEL_ID),
    )
    row = c.fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="File not found")
    
    try:
        if not row["telegram_deleted"]:
            await bot.delete_messages(CHANNEL_ID, row["message_id"])
        c.execute(
            "DELETE FROM files WHERE file_id = ? AND channel_id = ?",
            (file_id, CHANNEL_ID),
        )
        conn.commit()
    finally:
        conn.close()
    return {"status": "deleted"}

@app.post("/api/files/batch-delete")
async def batch_delete_files(request: Request, x_auth: str = Header("")):
    verify_auth(x_auth)
    data = await request.json()
    file_ids = data.get("ids") if isinstance(data, dict) else None
    if not isinstance(file_ids, list) or len(file_ids) > 500:
        raise HTTPException(status_code=400, detail="Provide at most 500 file IDs.")
    if not file_ids:
        return {"status": "ok", "deleted": 0, "failed": 0}

    conn = connect_db()
    deleted = 0
    failed = 0
    try:
        c = conn.cursor()
        for file_id in file_ids:
            if (
                not isinstance(file_id, str)
                or not re.fullmatch(r"[A-Z0-9]{20}", file_id)
            ):
                failed += 1
                continue
            c.execute(
                "SELECT message_id, telegram_deleted FROM files "
                "WHERE file_id = ? AND channel_id = ?",
                (file_id, CHANNEL_ID),
            )
            row = c.fetchone()
            if not row:
                failed += 1
                continue
            try:
                if not row["telegram_deleted"]:
                    await bot.delete_messages(CHANNEL_ID, row["message_id"])
                c.execute(
                    "DELETE FROM files WHERE file_id = ? AND channel_id = ?",
                    (file_id, CHANNEL_ID),
                )
                deleted += 1
            except Exception as exc:
                failed += 1
                print(
                    f"[batch_delete] File {file_id} could not be deleted: "
                    f"{sync_error_detail(exc)}"
                )
        conn.commit()
    finally:
        conn.close()
    return {"status": "ok", "deleted": deleted, "failed": failed}

@app.api_route("/dl/{message_id}", methods=["GET", "HEAD"], operation_id="dl_file_by_id")
@app.api_route("/dl/{message_id}/{filename:path}", methods=["GET", "HEAD"], operation_id="dl_file_by_id_name")
async def dl_file(
    message_id: int,
    request: Request,
    filename: str = "",
    x_auth: str = Header(""),
):
    return await stream_file(
        message_id=message_id, request=request, filename=filename, dl=1, x_auth=x_auth
    )

@app.api_route("/stream/{message_id}", methods=["GET", "HEAD"], operation_id="stream_file_by_id")
@app.api_route("/stream/{message_id}/{filename:path}", methods=["GET", "HEAD"], operation_id="stream_file_by_id_name")
async def stream_file(
    message_id: int,
    request: Request,
    filename: str = "",
    dl: int = 0,
    x_auth: str = Header(""),
):
    conn = connect_db()
    try:
        c = conn.cursor()
        c.execute(
            "SELECT id, message_id, name, size, mime_type, telegram_deleted, "
            "owner_user_id, share_token FROM files "
            "WHERE message_id = ? AND channel_id = ?",
            (message_id, CHANNEL_ID),
        )
        row = c.fetchone()
        row = dict(row) if row else None
    finally:
        conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="File not found")
    row["_private"] = authorize_file_access(
        request, row, x_auth, request.query_params.get("share_token")
    )
    if row["telegram_deleted"]:
        raise HTTPException(status_code=404, detail="Media has been deleted from Telegram")
    return await stream_telegram_media(message_id, request, filename, dl, row)


async def stream_telegram_media(
    message_id: int,
    request: Request,
    filename: str,
    dl: int,
    row: dict,
):
    msg = await bot.get_messages(CHANNEL_ID, message_id)
    if not msg or not msg.media:
        raise HTTPException(status_code=404, detail="Media not found on Telegram")

    media = getattr(msg, msg.media.value)
    if isinstance(media, (list, tuple)):
        media = media[-1]
    file_size = getattr(media, "file_size", None) or row["size"]
    file_name = filename or getattr(media, "file_name", None) or row["name"]
    mime_type = getattr(media, "mime_type", None) or row["mime_type"]

    guessed_type, _ = mimetypes.guess_type(file_name)
    if guessed_type:
        mime_type = guessed_type
    elif not mime_type or mime_type == "application/octet-stream":
        mime_type = "application/pdf" if file_name.lower().endswith(".pdf") else "application/octet-stream"

    range_header = request.headers.get("Range", "").strip()

    is_range = False
    start = 0
    end = file_size - 1

    if range_header and range_header.startswith("bytes="):
        is_range = True
        rng = range_header.replace("bytes=", "").strip()
        if "," in rng:
            rng = rng.split(",")[0].strip()
        parts = rng.split("-")
        p0 = parts[0].strip() if len(parts) > 0 else ""
        p1 = parts[1].strip() if len(parts) > 1 else ""

        if not p0 and not p1:
            is_range = False
        elif not p0:
            # Suffix range: bytes=-65536
            try:
                suffix = int(p1)
                if suffix <= 0:
                    return Response(status_code=416, headers={"Content-Range": f"bytes */{file_size}"})
                start = max(0, file_size - suffix)
                end = file_size - 1
            except ValueError:
                return Response(status_code=416, headers={"Content-Range": f"bytes */{file_size}"})
        elif not p1:
            # Prefix range: bytes=1048576-
            try:
                start = int(p0)
                end = file_size - 1
            except ValueError:
                return Response(status_code=416, headers={"Content-Range": f"bytes */{file_size}"})
        else:
            # Specific range: bytes=100-200
            try:
                start = int(p0)
                end = int(p1)
            except ValueError:
                return Response(status_code=416, headers={"Content-Range": f"bytes */{file_size}"})

        if start >= file_size or start > end:
            return Response(status_code=416, headers={"Content-Range": f"bytes */{file_size}"})
        end = min(end, file_size - 1)

    total_to_send = (end - start) + 1 if file_size > 0 else 0
    is_download = (dl == 1 or request.query_params.get("dl") == "1")
    disposition = "attachment" if is_download else "inline"

    safe_ascii_name = file_name.encode("ascii", "ignore").decode("ascii").replace('"', '').strip() or f"file_{message_id}"
    quoted_utf8_name = urllib.parse.quote(file_name)

    headers = {
        "Accept-Ranges": "bytes",
        "Content-Length": str(total_to_send),
        "Content-Disposition": f'{disposition}; filename="{safe_ascii_name}"; filename*=UTF-8\'\'{quoted_utf8_name}',
    }
    if row.get("_private"):
        headers["Cache-Control"] = "private, no-store"

    if is_range:
        headers["Content-Range"] = f"bytes {start}-{end}/{file_size}"

    if request.method == "HEAD":
        return Response(status_code=206 if is_range else 200, headers=headers, media_type=mime_type)

    chunk_size = 1024 * 1024
    offset_chunks = start // chunk_size
    skip_bytes = start % chunk_size
    chunks_limit = ((end // chunk_size) - offset_chunks) + 1

    async def media_generator():
        sent = 0
        first = True
        try:
            async for chunk in bot.stream_media(msg, offset=offset_chunks, limit=chunks_limit):
                if first and skip_bytes:
                    chunk = chunk[skip_bytes:]
                    first = False
                if sent + len(chunk) > total_to_send:
                    chunk = chunk[:total_to_send - sent]
                yield chunk
                sent += len(chunk)
                if sent >= total_to_send:
                    break
        except (asyncio.CancelledError, GeneratorExit):
            pass

    return StreamingResponse(
        media_generator(),
        status_code=206 if is_range else 200,
        media_type=mime_type,
        headers=headers
    )

DIST_INDEX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dist", "index.html")
PLATFORM_PAGE_NAMES = {
    "login",
    "signup",
    "forgot-password",
    "dashboard",
    "files",
    "photos",
    "videos",
    "documents",
    "audio",
    "shared",
    "favorites",
    "recycle-bin",
    "recent",
    "profile",
    "settings",
    "activity",
    "notifications",
    "vault",
    "admin",
    "admin-login",
    "admin-users",
    "admin-files",
    "admin-analytics",
    "admin-settings",
    "admin-logs",
    "others",
    "404",
}


@app.get("/{page_name}.html", response_class=HTMLResponse)
async def serve_platform_page(page_name: str, request: Request):
    if page_name not in PLATFORM_PAGE_NAMES:
        not_found_page = os.path.join(os.path.dirname(DIST_INDEX), "404.html")
        if os.path.isfile(not_found_page):
            return FileResponse(not_found_page, status_code=404)
        raise HTTPException(status_code=404, detail="Page not found.")
    page_path = os.path.join(os.path.dirname(DIST_INDEX), f"{page_name}.html")
    if not os.path.isfile(page_path):
        raise HTTPException(
            status_code=503,
            detail="Frontend page build is not available. Rebuild the frontend.",
        )
    if page_name not in {"login", "signup", "forgot-password", "admin-login", "404"}:
        try:
            user = get_authenticated_user_context(request)
        except HTTPException as error:
            if error.status_code != 401:
                raise
            destination = urllib.parse.quote(
                f"{request.url.path}{'?' + request.url.query if request.url.query else ''}",
                safe="",
            )
            return RedirectResponse(
                url=f"/login.html?next={destination}", status_code=302
            )
        if page_name.startswith("admin-") or page_name == "admin":
            if user["role"] not in {"admin", "super_admin"}:
                return RedirectResponse(url="/dashboard.html", status_code=302)
    return FileResponse(page_path)

@app.api_route("/", methods=["GET", "HEAD"], response_class=HTMLResponse)
async def serve_ui(request: Request):
    try:
        get_authenticated_user_context(request)
    except HTTPException as error:
        if error.status_code != 401:
            raise
        destination = urllib.parse.quote(
            f"{request.url.path}{'?' + request.url.query if request.url.query else ''}",
            safe="",
        )
        return RedirectResponse(url=f"/login.html?next={destination}", status_code=302)
    if os.path.exists(DIST_INDEX):
        with open(DIST_INDEX, "r", encoding="utf-8") as f:
            return f.read()
    raise HTTPException(status_code=503, detail="Frontend build is not available")

@app.get("/api/files/by-message/{message_id}")
async def get_file_by_message_id(
    message_id: int,
    request: Request,
    response: Response,
    x_auth: str = Header(""),
    share_token: str | None = None,
):
    response.headers["Cache-Control"] = "private, no-store"
    conn = connect_db()
    try:
        c = conn.cursor()
        c.execute(
            """
            SELECT file_id, message_id, name, size, mime_type, folder, caption,
                   channel_id, created_at, duration, is_favorite, owner_user_id, share_token
            FROM files WHERE message_id = ? AND channel_id = ? AND telegram_deleted = 0
            """,
            (message_id, CHANNEL_ID),
        )
        row = c.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="File not found")
        authorize_file_access(request, dict(row), x_auth, share_token)
        file_data = serialize_file_row(row)
        folder = file_data.get("folder", "/")
        if share_token:
            siblings = [file_data]
        else:
            access = get_drive_access(request, x_auth)
            owner_sql = "" if access["admin"] else " AND owner_user_id = ?"
            params = (folder, CHANNEL_ID) if access["admin"] else (
                folder, CHANNEL_ID, access["owner_user_id"]
            )
            c.execute(
                """
                SELECT file_id, message_id, name, size, mime_type, folder, created_at, duration
                FROM files WHERE folder = ? AND channel_id = ? AND telegram_deleted = 0
                """ + owner_sql + " ORDER BY id ASC",
                params,
            )
            siblings = [serialize_file_row(r) for r in c.fetchall()]
    finally:
        conn.close()
    file_data["siblings"] = siblings
    return file_data

@app.api_route("/watch/{message_id:int}", methods=["GET", "HEAD"], response_class=HTMLResponse)
async def serve_watch_page(message_id: int, request: Request):
    token = request.query_params.get("share_token")
    if token:
        conn = connect_db()
        try:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT 1 FROM files WHERE message_id = ? AND share_token = ? "
                "AND channel_id = ? AND telegram_deleted = 0",
                (message_id, token, CHANNEL_ID),
            )
            valid = cursor.fetchone() is not None
        finally:
            conn.close()
        if not valid:
            raise HTTPException(status_code=404, detail="Shared file not found.")
        if not os.path.isfile(DIST_INDEX):
            raise HTTPException(status_code=503, detail="Frontend build is not available.")
        return FileResponse(DIST_INDEX)
    return await serve_ui(request)

@app.api_route("/share/{token}", methods=["GET", "HEAD"])
async def redirect_shared_folder(token: str):
    conn = connect_db()
    c = conn.cursor()
    c.execute(
        "SELECT path FROM folders WHERE share_token = ? AND channel_id = ?",
        (token, CHANNEL_ID),
    )
    row = c.fetchone()
    conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="Shared folder not found")
    folder_path = urllib.parse.quote(row["path"], safe="")
    return RedirectResponse(url=f"/?folder={folder_path}")

@app.api_route("/f/{token}", methods=["GET", "HEAD"])
@app.api_route("/file/{token}", methods=["GET", "HEAD"])
@app.api_route("/v/{token}", methods=["GET", "HEAD"])
async def redirect_shared_file(token: str):
    conn = connect_db()
    c = conn.cursor()
    c.execute(
        "SELECT message_id FROM files WHERE share_token = ? AND channel_id = ?",
        (token, CHANNEL_ID),
    )
    row = c.fetchone()
    conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="File not found")
    return RedirectResponse(
        url=f"/watch/{row['message_id']}?share_token={urllib.parse.quote(token, safe='')}"
    )

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=PORT)
