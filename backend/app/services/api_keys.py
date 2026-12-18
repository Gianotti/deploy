"""API keys for programmatic access (pure helpers, no I/O).

A key looks like `dwm_<43 url-safe chars>`. Only its SHA-256 is stored; the plain key is shown
once, when it is created. `prefix` (the first 12 chars) identifies it in the admin list.
"""
import hashlib
import secrets
from datetime import datetime

PREFIX = "dwm_"
PREFIX_LEN = 12
ROLES = ("reader", "comercial", "admin", "admin_readonly")
# admin_readonly: reads everything an admin can (admin-only GETs included) but every other
# method is refused, so it can't modify or trigger anything.
READ_METHODS = ("GET", "HEAD", "OPTIONS")


def generate_key() -> str:
    return PREFIX + secrets.token_urlsafe(32)


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def key_prefix(key: str) -> str:
    return key[:PREFIX_LEN]


def looks_like_key(token: str | None) -> bool:
    return bool(token) and token.startswith(PREFIX) and len(token) > PREFIX_LEN


def key_state(revoked_at: datetime | None, expires_at: datetime | None, now: datetime) -> str:
    """'active' | 'revoked' | 'expired' (datetimes in the same convention, naive UTC)."""
    if revoked_at is not None:
        return "revoked"
    if expires_at is not None and expires_at <= now:
        return "expired"
    return "active"


def should_touch(last_used_at: datetime | None, now: datetime, every_s: int = 60) -> bool:
    """Whether to write last_used_at again (at most once a minute per key)."""
    return last_used_at is None or (now - last_used_at).total_seconds() >= every_s


def user_role(key_role: str) -> str:
    """Role the key acts with ('admin_readonly' acts as admin, limited by `read_only()`)."""
    return "admin" if key_role == "admin_readonly" else key_role


def read_only(key_role: str) -> bool:
    return key_role == "admin_readonly"


def allows_method(key_role: str, method: str) -> bool:
    return not read_only(key_role) or method.upper() in READ_METHODS
