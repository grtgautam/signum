"""The signed payload (section 7.1 of the build brief).

v1|<org_id>|<kiosk_id>|<amount_minor>|<currency>|<iat>|<exp>|<nonce>|<key_id>

Nine fields, pipe delimited, UTF-8. The verifier never rebuilds this string: it
checks the signature over the exact bytes it received and only then splits them.
"""

import base64
import re
from dataclasses import dataclass

VERSION = "v1"
FIELDS = 9
_CURRENCY = re.compile(r"^[A-Z]{3}$")
_NONCE = re.compile(r"^[A-Za-z0-9_-]{22}$")
# ids are Crockford base32; the column holds 16 characters, so a longer field
# is not one of ours and must be refused before it reaches a query or a log row.
_ID = re.compile(r"^[A-Z0-9]{1,16}$")


class PayloadError(ValueError):
    """The payload is not one of ours."""


def b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def b64d(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def build(
    *, org_id: str, kiosk_id: str, amount_minor: int, currency: str, iat: int, exp: int,
    nonce: str, key_id: str,
) -> str:
    # Join the nine signed fields into the v1 payload text.
    return "|".join(
        [VERSION, org_id, kiosk_id, str(amount_minor), currency, str(iat), str(exp), nonce, key_id]
    )


@dataclass(frozen=True)
class Payload:
    payload: str
    v: str
    org_id: str
    kiosk_id: str
    amount_minor: int
    currency: str
    iat: int
    exp: int
    nonce: str
    key_id: str

    @property
    def raw(self) -> bytes:
        # The payload bytes that were signed.
        return self.payload.encode("utf-8")

    def fields(self) -> dict[str, str]:
        # Named view of the payload for the verifier page.
        return {
            "v": self.v,
            "organisation": self.org_id,
            "kiosk": self.kiosk_id,
            "amount_minor": str(self.amount_minor),
            "currency": self.currency,
            "issued_at": str(self.iat),
            "expires_at": str(self.exp),
            "nonce": self.nonce,
            "key_id": self.key_id,
        }


def parse(raw: bytes) -> Payload:
    """Split the exact bytes. Raises PayloadError instead of guessing."""
    try:
        text = raw.decode("ascii")
    except UnicodeDecodeError as exc:
        raise PayloadError("not ascii") from exc

    parts = text.split("|")
    if len(parts) != FIELDS:
        raise PayloadError(f"expected {FIELDS} fields, found {len(parts)}")
    v, org_id, kiosk_id, amount, currency, iat, exp, nonce, key_id = parts
    if v != VERSION:
        raise PayloadError("unknown version")
    if not (_ID.match(org_id) and _ID.match(kiosk_id) and _ID.match(key_id)):
        raise PayloadError("identifier has the wrong shape")
    if not amount.isdigit() or int(amount) <= 0:
        raise PayloadError("amount is not a positive integer")
    if not _CURRENCY.match(currency):
        raise PayloadError("currency is not three uppercase letters")
    if not (iat.isdigit() and exp.isdigit()):
        raise PayloadError("timestamps are not integers")
    if int(exp) <= int(iat):
        raise PayloadError("expiry is not after issue time")
    if not _NONCE.match(nonce):
        raise PayloadError("nonce has the wrong shape")

    return Payload(
        payload=text, v=v, org_id=org_id, kiosk_id=kiosk_id, amount_minor=int(amount),
        currency=currency, iat=int(iat), exp=int(exp), nonce=nonce, key_id=key_id,
    )
