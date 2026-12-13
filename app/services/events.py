"""Security events (FR-13).

A refused scan still writes a row. The row never contains the nonce, the full
address or a session token, because those are secrets in their own right.
"""

from sqlalchemy.ext.asyncio import AsyncSession

from ..ids import new_id
from ..models import SecurityEvent

BAD_SIGNATURE = "bad_signature"
EXPIRED = "expired_code"
REPEATED = "repeated_scan"
CHANGED = "changed_payload"
INACTIVE_KIOSK = "inactive_kiosk"
UNKNOWN_CODE = "unknown_code"
KIOSK_AUTH_FAILED = "kiosk_auth_failed"
KIOSK_DISABLED = "kiosk_disabled"
KIOSK_REVOKED = "kiosk_revoked"
RATE_LIMITED = "rate_limited"
SECOND_DEVICE = "code_second_device"

REASONS = {
    BAD_SIGNATURE: "bad-signature",
    EXPIRED: "expired",
    REPEATED: "used",
    CHANGED: "changed",
    INACTIVE_KIOSK: "inactive",
    UNKNOWN_CODE: "unknown",
    SECOND_DEVICE: "used",
}

LABELS = {
    BAD_SIGNATURE: "Bad signature",
    EXPIRED: "Expired code",
    REPEATED: "Repeated scan",
    CHANGED: "Changed payload",
    INACTIVE_KIOSK: "Inactive kiosk",
    UNKNOWN_CODE: "Unknown code",
    SECOND_DEVICE: "Second device on one code",
    KIOSK_AUTH_FAILED: "Kiosk authentication failed",
    KIOSK_DISABLED: "Disabled kiosk",
    KIOSK_REVOKED: "Revoked kiosk",
    RATE_LIMITED: "Rate limited",
}


async def log(
    session: AsyncSession, *, type: str, organisation_id: str | None = None,
    kiosk_id_verified: str | None = None, kiosk_id_claimed: str | None = None,
    source_ip: str | None = None,
) -> SecurityEvent:
    event = SecurityEvent(
        id=new_id(),
        organisation_id=organisation_id[:16] if organisation_id else None,
        kiosk_id_verified=kiosk_id_verified,
        # the claim comes from an untrusted payload; the column holds 16 characters
        kiosk_id_claimed=kiosk_id_claimed[:16] if kiosk_id_claimed else None,
        type=type,
        source_ip=source_ip,
    )
    session.add(event)
    return event
