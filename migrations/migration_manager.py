from migrations.versioned_migrations import v0001_auth
from migrations.versioned_migrations import v0002_user_ownership


MIGRATIONS = (v0001_auth, v0002_user_ownership)


def apply_migrations(connection) -> None:
    cursor = connection.cursor()
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS migration_history (
            migration_id TEXT PRIMARY KEY,
            applied_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )

    for migration in MIGRATIONS:
        cursor.execute(
            "SELECT 1 FROM migration_history WHERE migration_id = ?",
            (migration.MIGRATION_ID,),
        )
        if cursor.fetchone():
            continue
        migration.up(cursor)
        cursor.execute(
            "INSERT INTO migration_history (migration_id) VALUES (?)",
            (migration.MIGRATION_ID,),
        )
