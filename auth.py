import hashlib
import hmac
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from database import connect_db


AUTH_COOKIE_NAME = "darzdrive_session"
AUTH_COOKIE_SECURE = os.getenv("AUTH_COOKIE_SECURE", "true").lower() != "false"
SESSION_DURATION = timedelta(days=14)
MAX_IDENTIFIER_ATTEMPTS = 5
MAX_IP_ATTEMPTS = 30
_DUMMY_PASSWORD_HASH = None

router = APIRouter(prefix="/api/auth", tags=["authentication"])


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=2**14,
        r=8,
        p=1,
        dklen=64,
        maxmem=64 * 1024 * 1024,
    )
    return f"scrypt$16384$8$1${salt.hex()}${derived.hex()}"


def verify_password(password: str, encoded_hash: str) -> bool:
    try:
        algorithm, n, r, p, salt_hex, digest_hex = encoded_hash.split("$")
        if algorithm != "scrypt":
            return False
        derived = hashlib.scrypt(
            password.encode("utf-8"),
            salt=bytes.fromhex(salt_hex),
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(bytes.fromhex(digest_hex)),
            maxmem=64 * 1024 * 1024,
        )
        return hmac.compare_digest(derived.hex(), digest_hex)
    except (ValueError, TypeError):
        return False


def generate_account_id() -> str:
    return str(secrets.randbelow(9_000_000) + 1_000_000)


def hash_session_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _utc_timestamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _request_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _check_same_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    if not origin:
        return
    expected_host = urlsplit(str(request.base_url)).netloc
    if urlsplit(origin).netloc != expected_host:
        raise HTTPException(status_code=403, detail="Cross-origin request rejected.")


def _public_user(row) -> dict:
    return {
        "account_id": row["account_id"],
        "username": row["username"],
        "email": row["email"],
        "phone": row["phone"],
        "role": row["role"],
        "status": row["status"],
        "email_verified": bool(row["email_verified"]),
        "phone_verified": bool(row["phone_verified"]),
        "created_at": row["created_at"],
    }


def _validate_registration(payload) -> dict:
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Expected a JSON object.")

    username = payload.get("username")
    email = payload.get("email")
    phone = payload.get("phone") or None
    password = payload.get("password")
    confirmation = payload.get("confirm_password")

    if not isinstance(username, str) or not re.fullmatch(
        r"[A-Za-z0-9_.-]{3,32}", username
    ):
        raise HTTPException(
            status_code=400,
            detail="Username must be 3–32 characters using letters, numbers, '.', '_' or '-'.",
        )
    if (
        not isinstance(email, str)
        or len(email) > 254
        or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email)
    ):
        raise HTTPException(status_code=400, detail="Enter a valid email address.")
    if phone is not None and (
        not isinstance(phone, str)
        or not re.fullmatch(r"\+?[0-9() .-]{7,24}", phone)
    ):
        raise HTTPException(status_code=400, detail="Enter a valid phone number.")
    if not isinstance(password, str) or len(password) < 12 or len(password) > 256:
        raise HTTPException(
            status_code=400, detail="Password must be between 12 and 256 characters."
        )
    if password != confirmation:
        raise HTTPException(status_code=400, detail="Passwords do not match.")

    return {
        "username": username,
        "email": email.strip().lower(),
        "phone": phone.strip() if phone else None,
        "password_hash": hash_password(password),
    }


def _create_user(cursor, user_data: dict):
    cursor.execute(
        "SELECT 1 FROM users WHERE username = ? COLLATE NOCASE "
        "OR email = ? COLLATE NOCASE",
        (user_data["username"], user_data["email"]),
    )
    if cursor.fetchone():
        raise HTTPException(
            status_code=409, detail="An account with that username or email already exists."
        )

    for _ in range(10):
        account_id = generate_account_id()
        try:
            cursor.execute(
                """
                INSERT INTO users (account_id, username, email, phone, password_hash)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    account_id,
                    user_data["username"],
                    user_data["email"],
                    user_data["phone"],
                    user_data["password_hash"],
                ),
            )
        except Exception:
            cursor.execute(
                "SELECT 1 FROM users WHERE username = ? COLLATE NOCASE "
                "OR email = ? COLLATE NOCASE",
                (user_data["username"], user_data["email"]),
            )
            if cursor.fetchone():
                raise HTTPException(
                    status_code=409,
                    detail="An account with that username or email already exists.",
                ) from None
            cursor.execute("SELECT 1 FROM users WHERE account_id = ?", (account_id,))
            if cursor.fetchone():
                continue
            raise

        cursor.execute(
            "SELECT account_id, username, email, phone, role, status, "
            "email_verified, phone_verified, created_at FROM users WHERE account_id = ?",
            (account_id,),
        )
        return cursor.fetchone()
    raise RuntimeError("Unable to allocate a unique account ID after repeated collisions.")


def _record_login_failure(cursor, identifier: str, ip_address: str) -> None:
    cursor.execute(
        "INSERT INTO auth_login_attempts (identifier_hash, ip_hash) VALUES (?, ?)",
        (_request_hash(identifier.strip().lower()), _request_hash(ip_address)),
    )


def _login_is_limited(cursor, identifier: str, ip_address: str) -> bool:
    identifier_hash = _request_hash(identifier.strip().lower())
    ip_hash = _request_hash(ip_address)
    cursor.execute(
        """
        SELECT COUNT(*) FROM auth_login_attempts
        WHERE identifier_hash = ?
          AND created_at >= datetime('now', '-15 minutes')
        """,
        (identifier_hash,),
    )
    identifier_attempts = int(cursor.fetchone()[0])
    cursor.execute(
        """
        SELECT COUNT(*) FROM auth_login_attempts
        WHERE ip_hash = ?
          AND created_at >= datetime('now', '-1 hour')
        """,
        (ip_hash,),
    )
    ip_attempts = int(cursor.fetchone()[0])
    return (
        identifier_attempts >= MAX_IDENTIFIER_ATTEMPTS
        or ip_attempts >= MAX_IP_ATTEMPTS
    )


def _issue_session(cursor, user_id: int, request: Request) -> str:
    token = secrets.token_urlsafe(32)
    expires_at = _utc_timestamp(datetime.now(timezone.utc) + SESSION_DURATION)
    client_ip = request.client.host if request.client else ""
    cursor.execute(
        """
        INSERT INTO sessions (user_id, token_hash, expires_at, user_agent, ip_hash)
        VALUES (?, ?, ?, ?, ?)
        """,
        (
            user_id,
            hash_session_token(token),
            expires_at,
            request.headers.get("user-agent", "")[:512],
            _request_hash(client_ip),
        ),
    )
    return token


def _set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        AUTH_COOKIE_NAME,
        token,
        max_age=int(SESSION_DURATION.total_seconds()),
        httponly=True,
        secure=AUTH_COOKIE_SECURE,
        samesite="strict",
        path="/",
    )


def get_current_user(request: Request) -> dict:
    token = request.cookies.get(AUTH_COOKIE_NAME)
    if not token:
        raise HTTPException(status_code=401, detail="Authentication required.")
    conn = connect_db()
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT u.account_id, u.username, u.email, u.phone, u.role, u.status,
                   u.email_verified, u.phone_verified, u.created_at, u.id AS internal_id,
                   s.id AS session_id
            FROM sessions s JOIN users u ON u.id = s.user_id
            WHERE s.token_hash = ? AND s.revoked_at IS NULL AND s.expires_at > ?
            """,
            (hash_session_token(token), _utc_timestamp(datetime.now(timezone.utc))),
        )
        row = cursor.fetchone()
        if not row:
            raise HTTPException(status_code=401, detail="Session is invalid or expired.")
        if row["status"] != "active":
            cursor.execute(
                "UPDATE sessions SET revoked_at = CURRENT_TIMESTAMP WHERE id = ?",
                (row["session_id"],),
            )
            conn.commit()
            raise HTTPException(status_code=403, detail="This account is not active.")
        cursor.execute(
            "UPDATE sessions SET last_seen_at = CURRENT_TIMESTAMP WHERE id = ?",
            (row["session_id"],),
        )
        conn.commit()
        return _public_user(row)
    finally:
        conn.close()


@router.post("/register")
async def register(request: Request):
    _check_same_origin(request)
    payload = await request.json()
    user_data = _validate_registration(payload)
    conn = connect_db()
    try:
        cursor = conn.cursor()
        row = _create_user(cursor, user_data)
        conn.commit()
        return JSONResponse(
            {"user": _public_user(row)},
            headers={"Cache-Control": "no-store"},
        )
    except HTTPException:
        conn.rollback()
        raise
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@router.post("/login")
async def login(request: Request):
    global _DUMMY_PASSWORD_HASH
    _check_same_origin(request)
    payload = await request.json()
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Expected a JSON object.")
    identifier = payload.get("identifier")
    password = payload.get("password")
    if (
        not isinstance(identifier, str)
        or not identifier.strip()
        or len(identifier) > 254
        or not isinstance(password, str)
        or len(password) > 256
    ):
        raise HTTPException(status_code=400, detail="Provide an account identifier and password.")

    ip_address = request.client.host if request.client else "unknown"
    conn = connect_db()
    try:
        cursor = conn.cursor()
        if _login_is_limited(cursor, identifier, ip_address):
            raise HTTPException(status_code=429, detail="Too many login attempts. Try again later.")
        cursor.execute(
            "DELETE FROM auth_login_attempts "
            "WHERE created_at < datetime('now', '-1 day')"
        )
        normalized_identifier = identifier.strip()
        cursor.execute(
            """
            SELECT id, account_id, username, email, phone, password_hash, role, status,
                   email_verified, phone_verified, created_at
            FROM users
            WHERE username = ? COLLATE NOCASE OR email = ? COLLATE NOCASE
            """,
            (normalized_identifier, normalized_identifier),
        )
        row = cursor.fetchone()
        if _DUMMY_PASSWORD_HASH is None:
            _DUMMY_PASSWORD_HASH = hash_password("constant-time-login-check")
        password_valid = verify_password(
            password, row["password_hash"] if row else _DUMMY_PASSWORD_HASH
        )
        if not row or not password_valid or row["status"] != "active":
            _record_login_failure(cursor, normalized_identifier, ip_address)
            conn.commit()
            raise HTTPException(status_code=401, detail="Invalid account identifier or password.")

        cursor.execute(
            "DELETE FROM auth_login_attempts WHERE identifier_hash = ?",
            (_request_hash(normalized_identifier.lower()),),
        )
        token = _issue_session(cursor, row["id"], request)
        conn.commit()
        response = JSONResponse(
            {"user": _public_user(row)},
            headers={"Cache-Control": "no-store"},
        )
        _set_session_cookie(response, token)
        return response
    finally:
        conn.close()


@router.post("/logout")
async def logout(request: Request):
    _check_same_origin(request)
    token = request.cookies.get(AUTH_COOKIE_NAME)
    if token:
        conn = connect_db()
        try:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE sessions SET revoked_at = CURRENT_TIMESTAMP "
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
        AUTH_COOKIE_NAME,
        httponly=True,
        secure=AUTH_COOKIE_SECURE,
        samesite="strict",
        path="/",
    )
    return response


@router.get("/me")
async def current_user(request: Request):
    return JSONResponse(
        {"user": get_current_user(request)},
        headers={"Cache-Control": "no-store"},
    )
