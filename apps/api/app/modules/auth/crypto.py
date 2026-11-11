"""Password hashing (Argon2id) and opaque token helpers (ADR-004)."""

import hashlib
import hmac
import secrets
import threading
import unicodedata
from functools import lru_cache

import anyio
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

# RFC 9106 low-memory profile (t=3, m=64 MiB, p=4): argon2-cffi's default, above OWASP minimum.
_hasher = PasswordHasher()
# Hashing is CPU- and memory-bound: cap concurrent hashes so bursts cannot exhaust memory.
# A threading semaphore is used because hashing runs in worker threads, not on the event loop.
_hash_slots = threading.BoundedSemaphore(4)

PASSWORD_MIN_LENGTH = 12
PASSWORD_MAX_LENGTH = 128


def normalize_password(password: str) -> str:
    return unicodedata.normalize("NFKC", password)


def _hash_sync(password: str) -> str:
    with _hash_slots:
        return _hasher.hash(normalize_password(password))


def _verify_sync(password_hash: str, password: str) -> bool:
    with _hash_slots:
        try:
            return _hasher.verify(password_hash, normalize_password(password))
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return False


@lru_cache(maxsize=1)
def _dummy_hash() -> str:
    return _hasher.hash("larkova-dummy-password-for-timing-equalisation")


async def hash_password(password: str) -> str:
    return await anyio.to_thread.run_sync(_hash_sync, password)


async def verify_password(password_hash: str | None, password: str) -> bool:
    """Verify a password. Unknown users are checked against a dummy hash (same timing path)."""
    if password_hash is None:
        await anyio.to_thread.run_sync(_verify_sync, _dummy_hash(), password)
        return False
    return await anyio.to_thread.run_sync(_verify_sync, password_hash, password)


def password_needs_rehash(password_hash: str) -> bool:
    try:
        return _hasher.check_needs_rehash(password_hash)
    except InvalidHashError:
        return True


def new_token() -> str:
    """256-bit URL-safe random token."""
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def tokens_equal(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def email_fingerprint(email: str) -> str:
    """Hash of a normalised email, for audit and rate-limit keys without storing the address."""
    return hashlib.sha256(email.strip().lower().encode("utf-8")).hexdigest()
