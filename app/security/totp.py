"""Mandatory TOTP two-factor authentication (FR-28, FR-29, SEC-16).

RFC 6238 time-based one-time passwords with the standard library only:
HMAC-SHA1 over a 30-second counter, six digits, one step of clock drift
either way. No provider, no new dependency; any authenticator app works
(Google Authenticator, Microsoft Authenticator, Authy, Apple Passwords).

The shared secret is stored AES-256-GCM encrypted under PLATFORM_KEK,
bound to the user and purpose as additional authenticated data, so a
database copy alone does not reveal it and a blob cannot be moved to
another account. Recovery codes are high-entropy random values shown
once and stored only as SHA-256 hashes, like kiosk secrets.

Limits, stated plainly: TOTP codes can be phished in real time, and a
stolen live session cookie bypasses sign-in until it expires or the
session version is bumped. This is a second factor at sign-in, not
phishing-proof authentication.
"""

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

STEP_SECONDS = 30
DIGITS = 6
SECRET_BYTES = 20  # 160 bits, the RFC 4226 recommended minimum
RECOVERY_CODE_COUNT = 8
PENDING_ENROL_MINUTES = 10
MAX_FAILURES = 5
LOCK_MINUTES = 15


# ------------------------------------------------------------------- codes
def new_secret() -> bytes:
    return secrets.token_bytes(SECRET_BYTES)


def secret_base32(secret: bytes) -> str:
    """The form authenticator apps accept for manual entry."""
    return base64.b32encode(secret).decode().rstrip("=")


def code_for_step(secret: bytes, step: int) -> str:
    # The 6-digit code for one 30-second counter step.
    digest = hmac.new(secret, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return f"{value % 10 ** DIGITS:0{DIGITS}d}"


def current_step(at: float | None = None) -> int:
    # The current 30-second counter step.
    return int((time.time() if at is None else at) // STEP_SECONDS)


def verify(secret: bytes, code: str, *, at: float | None = None) -> int | None:
    """Return the matched time step, or None.

    One step of drift either way is accepted. The caller must require
    the returned step to be strictly greater than the last step used,
    which is what makes a code single-use inside its validity window.
    """
    cleaned = (code or "").replace(" ", "").strip()
    if len(cleaned) != DIGITS or not cleaned.isdigit():
        return None
    step = current_step(at)
    matched = None
    for candidate in (step - 1, step, step + 1):
        if hmac.compare_digest(code_for_step(secret, candidate), cleaned):
            matched = candidate
    return matched


def provisioning_uri(secret: bytes, *, account: str, issuer: str = "Signum") -> str:
    # otpauth:// address for authenticator apps.
    label = quote(f"{issuer}:{account}", safe="")
    return (
        f"otpauth://totp/{label}?secret={secret_base32(secret)}"
        f"&issuer={quote(issuer, safe='')}&algorithm=SHA1&digits={DIGITS}"
        f"&period={STEP_SECONDS}"
    )


# ------------------------------------------------------- secret at rest
def _aad(user_id: str, purpose: str) -> bytes:
    return f"totp:{purpose}:{user_id}".encode()


def encrypt_secret(secret: bytes, kek: bytes, *, user_id: str, purpose: str) -> bytes:
    # Encrypt a secret under the platform key, bound to user and purpose.
    nonce = secrets.token_bytes(12)
    return nonce + AESGCM(kek).encrypt(nonce, secret, _aad(user_id, purpose))


def decrypt_secret(blob: bytes, kek: bytes, *, user_id: str, purpose: str) -> bytes:
    # Decrypt a stored secret for this user and purpose.
    return AESGCM(kek).decrypt(blob[:12], blob[12:], _aad(user_id, purpose))


# ------------------------------------------------------------ recovery
# Crockford-style alphabet without look-alike characters (0/O, 1/I/L).
_ALPHABET = "23456789ABCDEFGHJKMNPQRSTVWXYZ"


def new_recovery_codes(count: int = RECOVERY_CODE_COUNT) -> list[str]:
    """XXXX-XXXX-XXXX, about 59 bits each. Shown once, never stored raw."""
    codes = []
    for _ in range(count):
        raw = "".join(secrets.choice(_ALPHABET) for _ in range(12))
        codes.append(f"{raw[:4]}-{raw[4:8]}-{raw[8:]}")
    return codes


def normalise_recovery(code: str) -> str:
    # Upper-case letters and digits only, for comparing a recovery code.
    return "".join(ch for ch in (code or "").upper() if ch.isalnum())


def recovery_hash(code: str) -> bytes:
    # SHA-256 of a normalised recovery code.
    return hashlib.sha256(normalise_recovery(code).encode()).digest()


def looks_like_recovery(code: str) -> bool:
    # True when the text has the shape of a recovery code.
    cleaned = normalise_recovery(code)
    return len(cleaned) == 12 and all(ch in _ALPHABET for ch in cleaned)
