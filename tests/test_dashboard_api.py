import asyncio
import importlib
import os
import sqlite3
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from httpx import ASGITransport, AsyncClient

import auth
import database


DATABASE_URI = "file:dashboard-api?mode=memory&cache=shared"


def open_test_database():
    connection = sqlite3.connect(DATABASE_URI, uri=True)
    connection.row_factory = sqlite3.Row
    return connection


class DashboardApiTests(unittest.TestCase):
    PAGE_NAMES = (
        "login", "signup", "forgot-password", "dashboard", "files", "photos",
        "videos", "documents", "audio", "shared", "favorites", "recycle-bin",
        "recent", "profile", "settings", "activity", "notifications", "vault",
        "admin", "admin-login", "admin-users", "admin-files", "admin-analytics",
        "admin-settings", "admin-logs", "others", "404",
    )

    @classmethod
    def setUpClass(cls):
        cls.anchor = open_test_database()
        cls.anchor.execute(
            """
            CREATE TABLE files (
                id INTEGER PRIMARY KEY,
                message_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                size INTEGER NOT NULL,
                mime_type TEXT NOT NULL,
                folder TEXT DEFAULT '/',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        cls.anchor.execute(
            "INSERT INTO files (message_id, name, size, mime_type) "
            "VALUES (99, 'legacy-photo.png', 256, 'image/png')"
        )
        cls.anchor.execute(
            """
            CREATE TABLE folders (
                id INTEGER PRIMARY KEY,
                path TEXT NOT NULL UNIQUE,
                share_token TEXT UNIQUE,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        cls.anchor.execute("INSERT INTO folders (path) VALUES ('/')")
        cls.anchor.execute(
            """
            CREATE TABLE channel_sync_state (
                channel_id INTEGER PRIMARY KEY,
                last_message_id INTEGER NOT NULL DEFAULT 0,
                last_success_at TIMESTAMP,
                last_error TEXT
            )
            """
        )
        cls.anchor.execute(
            "INSERT INTO channel_sync_state (channel_id, last_message_id, last_success_at) "
            "VALUES (-100123, 99, '2026-12-01 00:00:00')"
        )
        cls.anchor.commit()
        with patch.dict(
            os.environ,
            {
                "CHANNEL_ID": "-100123",
                "ADMIN_PASS": "dashboard-test-admin-key",
                "API_ID": "1",
                "API_HASH": "test",
                "BOT_TOKEN": "test",
            },
        ), patch.object(database, "connect_db", side_effect=open_test_database):
            cls.main = importlib.import_module("main")
        cls.auth_connection_patch = patch.object(
            auth, "connect_db", side_effect=open_test_database
        )
        cls.auth_connection_patch.start()
        cls.client = AsyncClient(
            transport=ASGITransport(app=cls.main.app),
            base_url="http://testserver",
        )
        cls.connection = open_test_database()
        cls.connection.execute(
            """
            INSERT INTO files
                (message_id, name, size, mime_type, folder, channel_id, file_id)
            VALUES (101, 'photo.jpg', 1024, 'image/jpeg', '/', -100123,
                    'ABCDEFGHIJKLMNOPQRST')
            """
        )
        cls.connection.execute(
            """
            INSERT INTO files
                (message_id, name, size, mime_type, folder, channel_id, telegram_deleted, file_id)
            VALUES (102, 'gone.pdf', 2048, 'application/pdf', '/', -100123, 1,
                    'QRSTUVWXYZABCDEFGHIJ')
            """
        )
        cls.connection.execute(
            """
            INSERT INTO files
                (message_id, name, size, mime_type, folder, channel_id, file_id)
            VALUES (103, 'voice.ogg', 512, 'audio/ogg', '/', -100123,
                    'KLMNOPQRSTUVWXYZABCD')
            """
        )
        cls.connection.commit()

    def test_startup_backfills_legacy_rows_and_requests_history_reconciliation(self):
        legacy = self.connection.execute(
            "SELECT channel_id, file_id FROM files WHERE message_id = 99"
        ).fetchone()
        checkpoint = self.connection.execute(
            "SELECT last_success_at FROM channel_sync_state WHERE channel_id = -100123"
        ).fetchone()
        self.assertEqual(legacy["channel_id"], -100123)
        self.assertRegex(legacy["file_id"], r"^[A-Z0-9]{20}$")
        self.assertIsNone(checkpoint["last_success_at"])

    @classmethod
    def tearDownClass(cls):
        asyncio.run(cls.client.aclose())
        cls.auth_connection_patch.stop()
        cls.connection.close()
        cls.anchor.close()

    def test_files_endpoint_requires_admin_and_returns_real_category_stats(self):
        async def run():
            self.client.cookies.clear()
            denied = await self.client.get("/api/files?all_files=true")
            allowed = await self.client.get(
                "/api/files?all_files=true",
                headers={"x-auth": "dashboard-test-admin-key"},
            )
            return denied, allowed

        denied, allowed = asyncio.run(run())
        self.assertEqual(denied.status_code, 401)
        self.assertEqual(allowed.status_code, 200)
        payload = allowed.json()
        self.assertEqual(payload["stats"]["total_files"], 3)
        self.assertEqual(payload["stats"]["total_size"], 1792)
        self.assertEqual(payload["stats"]["missing_files"], 1)
        self.assertEqual(payload["category_stats"], [
            {"category": "Audio", "count": 1, "size": 512},
            {"category": "Image", "count": 2, "size": 1280},
        ])
        self.assertEqual(payload["folder_stats"], [
            {"path": "/", "count": 3, "size": 1792},
        ])
        image_record = next(row for row in payload["files"] if row["name"] == "photo.jpg")
        self.assertEqual(image_record["id"], "ABCDEFGHIJKLMNOPQRST")

    def test_files_endpoint_reports_missing_channel_configuration(self):
        original_channel_id = self.main.CHANNEL_ID
        self.main.CHANNEL_ID = 0
        try:
            response = asyncio.run(
                self.client.get(
                    "/api/files?all_files=true",
                    headers={"x-auth": "dashboard-test-admin-key"},
                )
            )
        finally:
            self.main.CHANNEL_ID = original_channel_id
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["detail"], "CHANNEL_ID is not configured.")

    def test_platform_pages_are_served_as_built_html(self):
        async def run():
            return await asyncio.gather(
                *(self.client.get(f"/{page}.html") for page in self.PAGE_NAMES)
            )

        responses = asyncio.run(run())
        public_pages = {"login", "signup", "forgot-password", "admin-login", "404"}
        for page, response in zip(self.PAGE_NAMES, responses):
            self.assertEqual(response.status_code, 200 if page in public_pages else 302, page)
            if page in public_pages:
                self.assertIn("<div id=\"root\"></div>", response.text)
                self.assertIn("/assets/main-", response.text)

    def test_registered_accounts_only_see_their_own_files(self):
        async def run():
            transport = ASGITransport(app=self.main.app)
            async with AsyncClient(transport=transport, base_url="https://testserver") as first, \
                    AsyncClient(transport=transport, base_url="https://testserver") as second:
                first_register = await first.post(
                    "/api/auth/register",
                    json={
                        "username": "drive-owner-one",
                        "email": "drive-owner-one@example.test",
                        "phone": "+15555550201",
                        "password": "a sufficiently long password",
                        "confirm_password": "a sufficiently long password",
                    },
                )
                second_register = await second.post(
                    "/api/auth/register",
                    json={
                        "username": "drive-owner-two",
                        "email": "drive-owner-two@example.test",
                        "phone": "+15555550202",
                        "password": "a sufficiently long password",
                        "confirm_password": "a sufficiently long password",
                    },
                )
                first_id = self.connection.execute(
                    "SELECT id FROM users WHERE username = 'drive-owner-one'"
                ).fetchone()["id"]
                second_id = self.connection.execute(
                    "SELECT id FROM users WHERE username = 'drive-owner-two'"
                ).fetchone()["id"]
                self.connection.executemany(
                    """
                    INSERT INTO files
                        (message_id, name, size, mime_type, folder, channel_id, file_id, owner_user_id)
                    VALUES (?, ?, ?, ?, '/', -100123, ?, ?)
                    """,
                    [
                        (201, "first-private.jpg", 10, "image/jpeg", "AAAAAAAAAAAAAAAAAAAA", first_id),
                        (202, "second-private.jpg", 20, "image/jpeg", "BBBBBBBBBBBBBBBBBBBB", second_id),
                    ],
                )
                self.connection.commit()
                first_files = await first.get("/api/files?all_files=true")
                denied_file = await first.get("/api/files/by-message/202")
                denied_stream = await first.get("/stream/202")
                denied_admin_page = await first.get("/admin.html")
                self.connection.execute(
                    "UPDATE users SET role = 'admin' WHERE id = ?", (first_id,)
                )
                self.connection.commit()
                admin_files = await first.get("/api/files?all_files=true")
                allowed_admin_page = await first.get("/admin.html")
                return (
                    first_register,
                    second_register,
                    first_files,
                    denied_file,
                    denied_stream,
                    denied_admin_page,
                    admin_files,
                    allowed_admin_page,
                )

        (
            registered_one,
            registered_two,
            first_files,
            denied_file,
            denied_stream,
            denied_admin_page,
            admin_files,
            allowed_admin_page,
        ) = asyncio.run(run())
        self.assertEqual(registered_one.status_code, 200)
        self.assertEqual(registered_two.status_code, 200)
        self.assertEqual(
            [file["name"] for file in first_files.json()["files"]],
            ["first-private.jpg"],
        )
        self.assertEqual(denied_file.status_code, 404)
        self.assertEqual(denied_stream.status_code, 404)
        self.assertEqual(denied_admin_page.status_code, 302)
        admin_names = {file["name"] for file in admin_files.json()["files"]}
        self.assertIn("first-private.jpg", admin_names)
        self.assertIn("second-private.jpg", admin_names)
        self.assertEqual(allowed_admin_page.status_code, 200)

    def test_legacy_admin_cookie_authorizes_private_media_without_exposing_key(self):
        async def run():
            transport = ASGITransport(app=self.main.app)
            async with AsyncClient(transport=transport, base_url="https://testserver") as client:
                session = await client.post(
                    "/api/auth/admin-session",
                    headers={"x-auth": "dashboard-test-admin-key"},
                )
                media = await client.get("/stream/101")
                return session, media

        with patch.object(self.main.bot, "get_messages", new_callable=AsyncMock) as get_messages:
            get_messages.return_value = None
            session, media = asyncio.run(run())
        self.assertEqual(session.status_code, 200)
        self.assertIn("httponly", session.headers["set-cookie"].lower())
        self.assertNotIn("dashboard-test-admin-key", session.headers["set-cookie"])
        self.assertEqual(media.status_code, 404)
        self.assertEqual(media.json()["detail"], "Media not found on Telegram")

    def test_registered_upload_claims_its_record_if_channel_sync_inserted_first(self):
        async def run():
            transport = ASGITransport(app=self.main.app)
            async with AsyncClient(transport=transport, base_url="https://testserver") as client:
                registration = await client.post(
                    "/api/auth/register",
                    json={
                        "username": "race-upload-user",
                        "email": "race-upload@example.test",
                        "phone": "+15555550203",
                        "password": "a sufficiently long password",
                        "confirm_password": "a sufficiently long password",
                    },
                )
                user_id = self.connection.execute(
                    "SELECT id FROM users WHERE username = 'race-upload-user'"
                ).fetchone()["id"]
                self.connection.execute(
                    """
                    INSERT INTO files
                        (message_id, name, size, mime_type, folder, channel_id, file_id)
                    VALUES (204, 'race-file.txt', 4, 'text/plain', '/', -100123,
                            'CCCCCCCCCCCCCCCCCCCC')
                    """
                )
                self.connection.commit()
                uploaded = await client.post(
                    "/api/upload",
                    data={"folder": "/"},
                    files={"file": ("race-file.txt", b"data", "text/plain")},
                )
                owned_files = await client.get("/api/files?all_files=true")
                owner = self.connection.execute(
                    "SELECT owner_user_id FROM files WHERE message_id = 204"
                ).fetchone()["owner_user_id"]
                return registration, uploaded, owned_files, owner, user_id

        message = SimpleNamespace(
            id=204,
            date=datetime.now(timezone.utc),
            caption="Folder: `/` | File: `race-file.txt`",
            media=None,
        )
        with patch.object(self.main.bot, "send_document", new_callable=AsyncMock) as send_document:
            send_document.return_value = message
            registration, uploaded, owned_files, owner, user_id = asyncio.run(run())
        self.assertEqual(registration.status_code, 200)
        self.assertEqual(uploaded.status_code, 200)
        self.assertEqual(owner, user_id)
        self.assertEqual(
            [file["name"] for file in owned_files.json()["files"]],
            ["race-file.txt"],
        )

    def test_guest_session_cannot_read_drive_or_admin_pages(self):
        async def run():
            transport = ASGITransport(app=self.main.app)
            async with AsyncClient(transport=transport, base_url="https://testserver") as client:
                guest = await client.post("/api/auth/guest")
                files = await client.get("/api/files?all_files=true")
                admin_page = await client.get("/admin-users.html")
                return guest, files, admin_page

        guest, files, admin_page = asyncio.run(run())
        self.assertEqual(guest.status_code, 200)
        self.assertEqual(guest.json()["user"]["role"], "guest")
        self.assertEqual(files.status_code, 403)
        self.assertEqual(admin_page.status_code, 302)

    def test_unknown_html_page_uses_real_not_found_page(self):
        response = asyncio.run(self.client.get("/not-a-page.html"))
        self.assertEqual(response.status_code, 404)
        self.assertIn("<div id=\"root\"></div>", response.text)


if __name__ == "__main__":
    unittest.main()
