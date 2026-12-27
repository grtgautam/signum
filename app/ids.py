"""Identifiers, references and tokens.

Crockford base32, 12 characters, 60 bits. Short enough to sit inside a QR
payload without wasting symbol space.
"""

import base64
import hashlib
import hmac
import secrets
import time

_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # Crockford: no I, L, O, U
_REF_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def new_id() -> str:
    """12 characters of Crockford base32 from 60 random bits."""
    n = secrets.randbits(60)
    out = []
    for _ in range(12):
        out.append(_ALPHABET[n & 31])
        n >>= 5
    return "".join(reversed(out))


def ref() -> str:
    """Human reference such as K7F2-91QX."""
    raw = "".join(secrets.choice(_REF_ALPHABET) for _ in range(8))
    return f"{raw[:4]}-{raw[4:]}"


def token(nbytes: int = 32) -> str:
    # Random URL-safe token, base64 without padding.
    return base64.urlsafe_b64encode(secrets.token_bytes(nbytes)).rstrip(b"=").decode()


def sha256(value: str | bytes) -> bytes:
    data = value.encode() if isinstance(value, str) else value
    return hashlib.sha256(data).digest()


def constant_time_eq(a: str | bytes, b: str | bytes) -> bool:
    # Compare two values without leaking time.
    left = a.encode() if isinstance(a, str) else a
    right = b.encode() if isinstance(b, str) else b
    return hmac.compare_digest(left, right)


def signed(secret: str, purpose: str, value: str) -> str:
    """A short proof of authorisation carried in a URL, e.g. a QR image link."""
    mac = hmac.new(secret.encode(), f"{purpose}:{value}".encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).rstrip(b"=").decode()


RESULT_TTL_SECONDS = 15 * 60


def result_token(secret: str, request_id: str, ttl_seconds: int = RESULT_TTL_SECONDS) -> str:
    """Short-lived proof that the holder paid this request (section 10.3).

    The token carries its own expiry, so a link that leaks stops working after
    fifteen minutes even though the request id never changes.
    """
    expires = int(time.time()) + ttl_seconds
    mac = hmac.new(
        secret.encode(), f"result:{request_id}:{expires}".encode(), hashlib.sha256
    ).digest()
    return f"{expires}.{base64.urlsafe_b64encode(mac).rstrip(b'=').decode()}"


def result_token_valid(secret: str, request_id: str, token: str) -> bool:
    # Check the receipt token's expiry and signature.
    if "." not in token:
        return False
    raw_expiry, signature = token.split(".", 1)
    if not raw_expiry.isdigit() or int(raw_expiry) < time.time():
        return False
    # rebuild with the same expiry rather than the current time
    mac = hmac.new(
        secret.encode(), f"result:{request_id}:{raw_expiry}".encode(), hashlib.sha256
    ).digest()
    expected = base64.urlsafe_b64encode(mac).rstrip(b"=").decode()
    return hmac.compare_digest(expected, signature)
