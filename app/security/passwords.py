"""Passwords (SEC-05) and account lockout."""

from datetime import datetime, timedelta, timezone

import anyio
import anyio.to_thread
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, VerificationError, InvalidHashError

from ..models import User

# Argon2id is deliberately slow, so it must not run on the event loop. Four
# workers bound the memory: 4 x 64 MiB, not 40 x 64 MiB.
_HASH_LIMITER = anyio.CapacityLimiter(4)

# RFC 9106 low-memory profile, which is the recommendation for a server that
# also holds a database. Parameters are stated so the thesis can quote them.
HASHER = PasswordHasher(time_cost=3, memory_cost=64 * 1024, parallelism=2, hash_len=32, salt_len=16)

MIN_LENGTH = 12


def hash_password(password: str) -> str:
    # Hash a password with Argon2id.
    return HASHER.hash(password)


async def hash_password_async(password: str) -> str:
    # Hash off the event loop with a worker limit.
    return await anyio.to_thread.run_sync(HASHER.hash, password, limiter=_HASH_LIMITER)


def verify_password(stored: str, password: str) -> bool:
    # Check a password against its stored hash.
    try:
        return HASHER.verify(stored, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


async def verify_password_async(stored: str, password: str) -> bool:
    # Verify off the event loop with a worker limit.
    return await anyio.to_thread.run_sync(
        verify_password, stored, password, limiter=_HASH_LIMITER
    )


def check_strength(password: str) -> str | None:
    """Return an error message, or None when the password is acceptable.

    A password needs the minimum length, one uppercase letter, one
    lowercase letter, one number and one symbol (a space does not count).
    """
    if len(password) < MIN_LENGTH:
        return f"Use at least {MIN_LENGTH} characters."
    if password.lower() in {"password1234", "123456789012", "qwertyuiop12"}:
        return "Choose a password that is not a common one."
    has_lower = any(ch.islower() for ch in password)
    has_upper = any(ch.isupper() for ch in password)
    has_digit = any(ch.isdigit() for ch in password)
    has_symbol = any(not ch.isalnum() and not ch.isspace() for ch in password)
    if not (has_lower and has_upper and has_digit and has_symbol):
        return (
            f"Use at least {MIN_LENGTH} characters, with an uppercase letter, "
            "a lowercase letter, a number and a symbol."
        )
    return None


def is_locked(user: User, now: datetime | None = None) -> bool:
    # True while the account lockout is still active.
    now = now or datetime.now(timezone.utc)
    return user.locked_until is not None and user.locked_until > now


def register_failure(user: User, max_failures: int, lock_minutes: int) -> None:
    # Count one wrong password and lock after the limit.
    user.failed_attempts += 1
    if user.failed_attempts >= max_failures:
        user.locked_until = datetime.now(timezone.utc) + timedelta(minutes=lock_minutes)
        user.failed_attempts = 0


def register_success(user: User) -> None:
    # Clear the failure count and lock after a good password.
    user.failed_attempts = 0
    user.locked_until = None
