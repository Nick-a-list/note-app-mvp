"""Authentication helpers: password hashing, session cookies, and the admin-token guard."""
import base64
import hashlib
import hmac
import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

import jwt
from fastapi import Cookie, Depends, Header, HTTPException, Response
from sqlalchemy.orm import Session

try:
    from .database import get_db, is_serverless
    from .models import User
except ImportError:
    from database import get_db, is_serverless
    from models import User

COOKIE_NAME = "session"
TOKEN_DAYS = 7
PBKDF2_ITERATIONS = 600_000  # stored inside each hash, so this can be raised later without breaking old logins

SECRET_KEY = os.getenv("SECRET_KEY")
if not SECRET_KEY:
    if is_serverless:
        # Fail closed: a random per-instance key would silently log users out on every cold start.
        raise RuntimeError("SECRET_KEY environment variable is required in production.")
    SECRET_KEY = "dev-only-insecure-secret-do-not-use-in-production"


# ---------- Passwords ----------

def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return "pbkdf2_sha256${}${}${}".format(
        PBKDF2_ITERATIONS,
        base64.b64encode(salt).decode(),
        base64.b64encode(digest).decode(),
    )


def verify_password(password: str, stored: str) -> bool:
    try:
        _, iterations, salt_b64, digest_b64 = stored.split("$")
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(digest_b64)
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, int(iterations))
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


def dummy_hash() -> str:
    """A hash that never matches. Verifying against it makes 'unknown user' take as long as 'wrong password'."""
    return "pbkdf2_sha256${}${}${}".format(
        PBKDF2_ITERATIONS,
        base64.b64encode(bytes(16)).decode(),
        base64.b64encode(bytes(32)).decode(),
    )


# ---------- Session cookie (signed JWT, no database lookup needed per request) ----------

def _create_token(user_id: int, epoch: int = 0) -> str:
    now = datetime.now(timezone.utc)
    payload = {"sub": str(user_id), "ep": epoch, "iat": now, "exp": now + timedelta(days=TOKEN_DAYS)}
    return jwt.encode(payload, SECRET_KEY, algorithm="HS256")


def set_session_cookie(response: Response, user_id: int, epoch: int = 0) -> None:
    response.set_cookie(
        COOKIE_NAME,
        _create_token(user_id, epoch),
        max_age=TOKEN_DAYS * 24 * 3600,
        httponly=True,          # JavaScript can't read it, which limits the damage of any XSS bug
        secure=is_serverless,   # HTTPS-only on Vercel; plain HTTP is fine for localhost
        samesite="lax",         # blocks cross-site requests from carrying the cookie (CSRF)
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(COOKIE_NAME, path="/")


def get_current_user_id(session: Optional[str] = Cookie(default=None), db: Session = Depends(get_db)) -> int:
    if not session:
        raise HTTPException(status_code=401, detail="Not authenticated.")
    try:
        payload = jwt.decode(session, SECRET_KEY, algorithms=["HS256"])
        user_id, epoch = int(payload["sub"]), int(payload.get("ep", 0))
    except (jwt.PyJWTError, KeyError, ValueError):
        raise HTTPException(status_code=401, detail="Session expired. Please log in again.")
    # One tiny lookup (on the connection the request uses anyway) so a changed password ends old sessions.
    row = db.query(User.session_epoch).filter(User.id == user_id).first()
    if row is None or row[0] != epoch:
        raise HTTPException(status_code=401, detail="Session expired. Please log in again.")
    return user_id


# ---------- Owner-only metrics ----------

def require_admin(x_admin_token: Optional[str] = Header(default=None)) -> None:
    expected = os.getenv("ADMIN_TOKEN")
    if not expected:
        raise HTTPException(status_code=404, detail="Not found.")  # feature is off until you set ADMIN_TOKEN
    if not x_admin_token or not hmac.compare_digest(x_admin_token.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Invalid admin token.")
