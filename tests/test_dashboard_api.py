import asyncio
import importlib
import os
import sqlite3
import unittest
from unittest.mock import patch

from httpx import ASGITransport, AsyncClient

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
        cls.connection.close()
        cls.anchor.close()

    def test_files_endpoint_requires_admin_and_returns_real_category_stats(self):
        async def run():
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
        self.assertTrue(all(response.status_code == 200 for response in responses))
        self.assertTrue(all("<div id=\"root\"></div>" in response.text for response in responses))
        self.assertTrue(all("/assets/main-" in response.text for response in responses))

    def test_unknown_html_page_uses_real_not_found_page(self):
        response = asyncio.run(self.client.get("/not-a-page.html"))
        self.assertEqual(response.status_code, 404)
        self.assertIn("<div id=\"root\"></div>", response.text)


if __name__ == "__main__":
    unittest.main()
