MIGRATION_ID = "0001_auth"


def up(cursor) -> None:
    statements = (
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id TEXT NOT NULL UNIQUE
                CHECK(length(account_id) = 7 AND account_id NOT GLOB '*[^0-9]*'),
            username TEXT NOT NULL COLLATE NOCASE UNIQUE,
            email TEXT NOT NULL COLLATE NOCASE UNIQUE,
            phone TEXT,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'user'
                CHECK(role IN ('user', 'guest', 'moderator', 'admin', 'super_admin')),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK(status IN ('active', 'suspended', 'deleted')),
            email_verified INTEGER NOT NULL DEFAULT 0 CHECK(email_verified IN (0, 1)),
            phone_verified INTEGER NOT NULL DEFAULT 0 CHECK(phone_verified IN (0, 1)),
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            token_hash TEXT NOT NULL UNIQUE,
            expires_at TIMESTAMP NOT NULL,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            last_seen_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            revoked_at TIMESTAMP,
            user_agent TEXT,
            ip_hash TEXT
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_sessions_user_active "
        "ON sessions (user_id, revoked_at, expires_at)",
        "CREATE INDEX IF NOT EXISTS idx_sessions_expiration "
        "ON sessions (expires_at)",
        """
        CREATE TABLE IF NOT EXISTS auth_login_attempts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            identifier_hash TEXT NOT NULL,
            ip_hash TEXT NOT NULL,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_auth_attempts_ip_time "
        "ON auth_login_attempts (ip_hash, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_auth_attempts_identifier_time "
        "ON auth_login_attempts (identifier_hash, created_at)",
    )
    for statement in statements:
        cursor.execute(statement)
