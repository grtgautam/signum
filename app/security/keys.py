"""Organisation signing keys, signatures and kiosk secrets (section 7.2 to 7.7)."""

import base64
import hashlib
import hmac
import secrets

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import (
    decode_dss_signature,
    encode_dss_signature,
)
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)

from ..ids import constant_time_eq, new_id


# ---------------------------------------------------------------- organisation keys
def generate(name_hint: str = "") -> tuple[str, bytes, bytes]:
    """Return (key_id, public DER, private DER). The key is created per organisation."""
    key = ec.generate_private_key(ec.SECP256R1())
    public_der = key.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    private_der = key.private_bytes(Encoding.DER, PrivateFormat.PKCS8, NoEncryption())
    return new_id(), public_der, private_der


def encrypt(private_der: bytes, kek: bytes) -> bytes:
    """AES-256-GCM, stored as nonce(12) || ciphertext || tag."""
    nonce = secrets.token_bytes(12)
    return nonce + AESGCM(kek).encrypt(nonce, private_der, None)


def decrypt(blob: bytes, kek: bytes) -> bytes:
    # Open a secret blob made by encrypt.
    return AESGCM(kek).decrypt(blob[:12], blob[12:], None)


def sign(private_der: bytes, message: bytes) -> bytes:
    """Raw 64-byte signature: r || s, 32 bytes each. Not DER, so WebCrypto takes it as is."""
    key = serialization.load_der_private_key(private_der, password=None)
    der = key.sign(message, ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    return r.to_bytes(32, "big") + s.to_bytes(32, "big")


def verify(public_der: bytes, message: bytes, signature: bytes) -> bool:
    # Check a 64-byte r||s signature with the public key.
    if len(signature) != 64:
        return False
    key = serialization.load_der_public_key(public_der)
    try:
        r = int.from_bytes(signature[:32], "big")
        s = int.from_bytes(signature[32:], "big")
        key.verify(encode_dss_signature(r, s), message, ec.ECDSA(hashes.SHA256()))
        return True
    except (InvalidSignature, ValueError):
        return False


def pem(public_der: bytes) -> str:
    # Public key as PEM text.
    key = serialization.load_der_public_key(public_der)
    return key.public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo).decode()


def jwk(public_der: bytes, key_id: str) -> dict:
    """Map a P-256 key to the JSON Web Key form WebCrypto imports."""
    key = serialization.load_der_public_key(public_der)
    numbers = key.public_numbers()

    def enc(value: int) -> str:
        # Base64url encode one 32-byte integer without padding.
        return base64.urlsafe_b64encode(value.to_bytes(32, "big")).rstrip(b"=").decode()

    return {
        "kty": "EC",
        "crv": "P-256",
        "x": enc(numbers.x),
        "y": enc(numbers.y),
        "kid": key_id,
        "use": "sig",
        "alg": "ES256",
    }


# ---------------------------------------------------------------- kiosk secrets
KIOSK_PREFIX = "ksk_"


def new_kiosk_secret() -> str:
    # Random kiosk secret with the ksk_ prefix.
    return KIOSK_PREFIX + base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()


def kiosk_secret_hash(secret: str) -> bytes:
    """SHA-256, not Argon2.

    The secret is 256 bits of platform-generated randomness, so there is nothing
    to guess and no dictionary to run; a slow hash would only cost latency on
    every kiosk request. A password is chosen by a person and needs Argon2id.
    """
    return hashlib.sha256(secret.encode()).digest()


_DUMMY_HASH = hashlib.sha256(b"dummy").digest()


def kiosk_secret_matches(presented: str, stored: bytes | None) -> bool:
    """Constant time, and the same work when the kiosk does not exist."""
    computed = hashlib.sha256(presented.encode()).digest()
    return hmac.compare_digest(computed, stored if stored is not None else _DUMMY_HASH) and stored is not None


def token_hash_matches(presented_hash: bytes, stored: bytes | None) -> bool:
    # Compare two hashes in constant time; False when none is stored.
    if stored is None:
        return False
    return hmac.compare_digest(presented_hash, stored)


__all__ = [
    "constant_time_eq", "decrypt", "encrypt", "generate", "jwk", "kiosk_secret_hash",
    "kiosk_secret_matches", "new_kiosk_secret", "pem", "sign", "token_hash_matches", "verify",
]
