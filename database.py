import os
import re
import turso_serverless


def _safe_error_message(error: Exception) -> str:
    message = str(error) or type(error).__name__
    for secret in (
        os.getenv("TURSO_DATABASE_URL", ""),
        os.getenv("TURSO_AUTH_TOKEN", ""),
    ):
        if secret:
            message = message.replace(secret, "[redacted]")
    return message


def connect_db():
    url = os.getenv("TURSO_DATABASE_URL", "").strip()
    token = os.getenv("TURSO_AUTH_TOKEN", "").strip()
    if not url:
        raise RuntimeError("TURSO_DATABASE_URL is required to start DarzDrive.")
    if not token:
        raise RuntimeError("TURSO_AUTH_TOKEN is required to start DarzDrive.")

    try:
        connection = turso_serverless.connect(url, auth_token=token)
    except Exception as exc:
        raise RuntimeError(
            f"Unable to create the Turso connection: {_safe_error_message(exc)}"
        ) from None
    connection.row_factory = turso_serverless.Row
    return connection


def table_columns(cursor, table_name: str) -> set[str]:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table_name):
        raise ValueError("Invalid database table name.")
    cursor.execute(f"SELECT * FROM {table_name} LIMIT 0")
    return {column[0] for column in cursor.description or ()}


def backfill_legacy_file_channel(cursor, channel_id: int) -> int:
    if not channel_id:
        return 0
    cursor.execute(
        "SELECT COUNT(*) FROM files WHERE channel_id IS NULL AND message_id > 0"
    )
    legacy_count = int(cursor.fetchone()[0])
    cursor.execute(
        "UPDATE files SET channel_id = ? "
        "WHERE channel_id IS NULL AND message_id > 0",
        (channel_id,),
    )
    return legacy_count


def startup_database_error(
    error: Exception, rollback_error: Exception | None = None
) -> RuntimeError:
    message = f"Turso database initialization failed: {_safe_error_message(error)}"
    if rollback_error:
        message += f"; rollback also failed: {_safe_error_message(rollback_error)}"
    return RuntimeError(message)
