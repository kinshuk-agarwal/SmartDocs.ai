"""Password hashing and session tokens (standard library only).

Passwords: scrypt (memory-hard) with a per-password random salt, stored as
``scrypt$<n>$<r>$<p>$<salt b64>$<hash b64>`` so parameters can be raised later without
breaking existing hashes. Verification is constant-time.

Session tokens: 256 random bits, URL-safe. Only their SHA-256 is stored, so a database leak
does not yield usable sessions.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

from .errors import AppError

SCRYPT_N, SCRYPT_R, SCRYPT_P = 2**14, 8, 1
_DKLEN = 32
MIN_PASSWORD_LENGTH = 10
MAX_PASSWORD_LENGTH = 256

# A fixed hash used to spend the same time verifying an unknown e-mail as a known one.
_DUMMY_SALT = b"smartdocs-dummy-salt"


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=_DKLEN, maxmem=64 * 1024 * 1024)


def validate_password(password: str) -> None:
    if not isinstance(password, str) or len(password) < MIN_PASSWORD_LENGTH:
        raise AppError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters", code="weak_password")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise AppError(f"Password must be at most {MAX_PASSWORD_LENGTH} characters", code="weak_password")
    if password.strip() != password or len(set(password)) < 4:
        raise AppError("Password is too simple", code="weak_password")


def hash_password(password: str) -> str:
    validate_password(password)
    salt = secrets.token_bytes(16)
    digest = _scrypt(password, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P)
    b64 = lambda b: base64.b64encode(b).decode("ascii")  # noqa: E731
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${b64(salt)}${b64(digest)}"


def verify_password(password: str, stored: str | None) -> bool:
    """Constant-time check. With ``stored=None`` it still does the work (no timing oracle)."""
    try:
        if stored is None:
            raise ValueError
        scheme, n, r, p, salt_b64, hash_b64 = stored.split("$")
        if scheme != "scrypt":
            raise ValueError
        expected = base64.b64decode(hash_b64)
        actual = _scrypt(password or "", base64.b64decode(salt_b64), int(n), int(r), int(p))
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        _scrypt(password or "", _DUMMY_SALT, SCRYPT_N, SCRYPT_R, SCRYPT_P)
        return False


def new_session_token() -> str:
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
