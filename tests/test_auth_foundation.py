import json
import sqlite3
import unittest
from http.cookies import SimpleCookie
from unittest.mock import patch

from fastapi import HTTPException
from starlette.requests import Request

import auth
from database import backfill_legacy_file_channel
from migrations.migration_manager import apply_migrations


class AuthFoundationTests(unittest.TestCase):
    def setUp(self):
        self.connection = sqlite3.connect(":memory:")
        self.connection.row_factory = sqlite3.Row
        apply_migrations(self.connection)
        self.connection.commit()

    def tearDown(self):
        self.connection.close()

    def test_password_hashes_are_salted_and_verified(self):
        first = auth.hash_password("correct horse battery staple")
        second = auth.hash_password("correct horse battery staple")
        self.assertNotEqual(first, second)
        self.assertTrue(auth.verify_password("correct horse battery staple", first))
        self.assertFalse(auth.verify_password("incorrect password", first))
        self.assertFalse(auth.verify_password("anything", "invalid-hash"))

    def test_account_ids_are_seven_random_digits(self):
        ids = {auth.generate_account_id() for _ in range(100)}
        self.assertEqual(len(ids), 100)
        self.assertTrue(all(len(account_id) == 7 and account_id.isdecimal() for account_id in ids))

    def test_migration_rerun_preserves_existing_file_data(self):
        existing_database = sqlite3.connect(":memory:")
        existing_database.row_factory = sqlite3.Row
        existing_database.execute(
            "CREATE TABLE files (id INTEGER PRIMARY KEY, name TEXT NOT NULL)"
        )
        existing_database.execute("INSERT INTO files (name) VALUES ('keep-me')")
        apply_migrations(existing_database)
        existing_database.commit()
        apply_migrations(existing_database)
        existing_database.commit()

        self.assertEqual(
            existing_database.execute("SELECT name FROM files").fetchone()["name"],
            "keep-me",
        )
        self.assertEqual(
            existing_database.execute(
                "SELECT COUNT(*) FROM migration_history WHERE migration_id = '0001_auth'"
            ).fetchone()[0],
            1,
        )
        existing_database.close()

    def test_account_id_constraint_rejects_non_numeric_values(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.connection.execute(
                "INSERT INTO users (account_id, username, email, password_hash) "
                "VALUES ('ABC1234', 'bad-id', 'bad-id@example.test', 'hash')"
            )

    def test_legacy_file_channel_backfill_preserves_rows_and_ignores_invalid_refs(self):
        cursor = self.connection.cursor()
        cursor.execute(
            "CREATE TABLE files (id INTEGER PRIMARY KEY, message_id INTEGER, channel_id INTEGER)"
        )
        cursor.executemany(
            "INSERT INTO files (message_id, channel_id) VALUES (?, ?)",
            [(101, None), (0, None), (202, -100123)],
        )
        changed = backfill_legacy_file_channel(cursor, -100123)

        self.assertEqual(changed, 1)
        rows = cursor.execute(
            "SELECT message_id, channel_id FROM files ORDER BY id"
        ).fetchall()
        self.assertEqual(
            [(row["message_id"], row["channel_id"]) for row in rows],
            [(101, -100123), (0, None), (202, -100123)],
        )

    def test_account_creation_retries_random_id_collision(self):
        cursor = self.connection.cursor()
        cursor.execute(
            "INSERT INTO users (account_id, username, email, password_hash) "
            "VALUES ('1234567', 'existing', 'existing@example.test', 'hash')"
        )
        user_data = {
            "username": "new-user",
            "email": "new@example.test",
            "phone": None,
            "password_hash": "hash",
        }
        with patch.object(auth, "generate_account_id", side_effect=["1234567", "7654321"]):
            user = auth._create_user(cursor, user_data)
        self.assertEqual(user["account_id"], "7654321")

    def test_duplicate_account_name_is_rejected(self):
        cursor = self.connection.cursor()
        auth._create_user(
            cursor,
            {
                "username": "unique-user",
                "email": "unique@example.test",
                "phone": None,
                "password_hash": "hash",
            },
        )
        with self.assertRaises(HTTPException) as error:
            auth._create_user(
                cursor,
                {
                    "username": "UNIQUE-USER",
                    "email": "other@example.test",
                    "phone": None,
                    "password_hash": "hash",
                },
            )
        self.assertEqual(error.exception.status_code, 409)


class AuthEndpointTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.database_uri = "file:auth-endpoints?mode=memory&cache=shared"
        self.anchor = self.open_connection()
        apply_migrations(self.anchor)
        self.anchor.commit()
        self.connection_patch = patch("auth.connect_db", side_effect=self.open_connection)
        self.connection_patch.start()

    def tearDown(self):
        self.connection_patch.stop()
        self.anchor.close()

    def open_connection(self):
        connection = sqlite3.connect(self.database_uri, uri=True)
        connection.row_factory = sqlite3.Row
        return connection

    def make_request(self, method, path, payload=None, cookie=None):
        body = json.dumps(payload or {}).encode("utf-8")
        headers = [(b"content-type", b"application/json")]
        if cookie:
            headers.append((b"cookie", cookie.encode("latin-1")))
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method,
            "scheme": "https",
            "path": path,
            "raw_path": path.encode("ascii"),
            "query_string": b"",
            "root_path": "",
            "headers": headers,
            "client": ("127.0.0.1", 1234),
            "server": ("example.test", 443),
        }
        received = False

        async def receive():
            nonlocal received
            if received:
                return {"type": "http.disconnect"}
            received = True
            return {"type": "http.request", "body": body, "more_body": False}

        return Request(scope, receive)

    async def test_register_login_current_user_and_logout(self):
        register_request = self.make_request(
            "POST",
            "/api/auth/register",
            {
                "username": "sample-user",
                "email": "sample@example.test",
                "phone": "",
                "password": "a sufficiently long password",
                "confirm_password": "a sufficiently long password",
            },
        )
        registered = json.loads((await auth.register(register_request)).body)
        account_id = registered["user"]["account_id"]
        self.assertEqual(len(account_id), 7)
        self.assertFalse(registered["user"]["email_verified"])

        login_request = self.make_request(
            "POST",
            "/api/auth/login",
            {"identifier": "SAMPLE-USER", "password": "a sufficiently long password"},
        )
        response = await auth.login(login_request)
        self.assertEqual(response.status_code, 200)
        cookie = SimpleCookie()
        cookie.load(response.headers["set-cookie"])
        session_cookie = cookie[auth.AUTH_COOKIE_NAME]
        self.assertTrue(session_cookie["httponly"])
        self.assertEqual(session_cookie["samesite"], "strict")

        current = json.loads((await auth.current_user(
            self.make_request(
                "GET",
                "/api/auth/me",
                cookie=f"{auth.AUTH_COOKIE_NAME}={session_cookie.value}",
            )
        )).body)
        self.assertEqual(current["user"]["account_id"], account_id)

        await auth.logout(
            self.make_request(
                "POST",
                "/api/auth/logout",
                cookie=f"{auth.AUTH_COOKIE_NAME}={session_cookie.value}",
            )
        )
        with self.assertRaises(HTTPException) as error:
            await auth.current_user(
                self.make_request(
                    "GET",
                    "/api/auth/me",
                    cookie=f"{auth.AUTH_COOKIE_NAME}={session_cookie.value}",
                )
            )
        self.assertEqual(error.exception.status_code, 401)


if __name__ == "__main__":
    unittest.main()
