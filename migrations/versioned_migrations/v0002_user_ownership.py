MIGRATION_ID = "0002_user_ownership"


def up(cursor) -> None:
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS guest_accounts (
            user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
            expires_at TIMESTAMP NOT NULL,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS legacy_admin_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            token_hash TEXT NOT NULL UNIQUE,
            expires_at TIMESTAMP NOT NULL,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            revoked_at TIMESTAMP
        )
        """
    )

    cursor.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'files'"
    )
    if not cursor.fetchone():
        return

    cursor.execute("SELECT * FROM files LIMIT 0")
    file_columns = {column[0] for column in cursor.description}
    if "owner_user_id" not in file_columns:
        cursor.execute(
            "ALTER TABLE files ADD COLUMN owner_user_id INTEGER "
            "REFERENCES users(id) ON DELETE SET NULL"
        )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_files_owner "
        "ON files (owner_user_id)"
    )
