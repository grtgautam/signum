"""Security events (FR-13).

A refused scan still writes a row, but the row never contains the nonce, a
session token or the raw source address. For the source it holds only a
pseudonymous reference hash (see security/ip.py): a daily-keyed hash of the
normalised address, bound to the organisation, which links repeat attempts
from one connection for one day without storing the address itself. The
deprecated raw-address column is always left NULL.

Retention is enforced here, on write, in the caller's transaction: stored
hashes past their 30-day expiry (or with no expiry) are nulled, and events
older than 365 days are deleted. There is no separate cleanup job, so a
hash can outlive its expiry in the table until the next event is written;
the model's ``source_ref`` masks it from the expiry moment either way. A
successful scan writes no event and therefore no source reference at all.
"""

from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..ids import new_id
from ..models import Membership, SecurityEvent
from ..security.ip import HASH_TTL, source_hash

# Events themselves are kept for a year; the source hash inside them only
# for HASH_TTL (30 days).
EVENT_RETENTION = timedelta(days=365)

# Flood cap: an unauthenticated scan endpoint must not let one source
# (or, with no usable source, one organisation) write unbounded
# rows. At most this many events of one type per source reference per
# minute are stored; further attempts in that minute are sampled away
# (the refusal itself is unchanged, and the stored rows still show the
# flood). A global per-type ceiling bounds a many-source flood too.
EVENT_CAP_PER_SOURCE_PER_MINUTE = 20
EVENT_CAP_PER_TYPE_PER_MINUTE = 300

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
# Account and payment-lifecycle events added for the review fixes.
SIGNIN_FAILED = "signin_failed"
TOTP_FAILED = "totp_failed"
CODE_EXPIRED = "code_expired_unused"
PAYMENT_CANCELLED = "payment_cancelled"
KIOSK_CANCELLED = "kiosk_cancelled"
PAYMENT_DECLINED = "payment_declined"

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
    SIGNIN_FAILED: "Failed sign-in",
    TOTP_FAILED: "Wrong sign-in code",
    CODE_EXPIRED: "Code expired unused",
    PAYMENT_CANCELLED: "Payment cancelled on the phone",
    KIOSK_CANCELLED: "Code cancelled at the kiosk",
    PAYMENT_DECLINED: "Payment declined",
}

# Plain words for the dashboard. "No payment was taken" is qualified where an
# earlier, separate payment on the same code may already exist (a repeat scan,
# an expired code that was paid before it expired, the first phone on a code):
# the claim is about this refused attempt, never about the code's whole life.
PLAIN = {
    BAD_SIGNATURE: (
        "A code could not be proved genuine, so it was refused. "
        "No payment was taken for this attempt."
    ),
    EXPIRED: (
        "A code was scanned after it ran out of time, so it was refused. "
        "No payment was taken for this attempt."
    ),
    REPEATED: (
        "A code that had already been used was scanned again, so this attempt "
        "was refused. No extra payment was taken."
    ),
    CHANGED: (
        "A code's details did not match our record, so it was refused. "
        "No payment was taken for this attempt."
    ),
    INACTIVE_KIOSK: (
        "A code was refused because the shop, location or kiosk is not active. "
        "No payment was taken for this attempt."
    ),
    UNKNOWN_CODE: (
        "A code we have no record of was refused. "
        "No payment was taken for this attempt."
    ),
    SECOND_DEVICE: (
        "A second phone tried to open a code already open on another phone, "
        "so it was refused. No payment was taken from the second phone."
    ),
    KIOSK_AUTH_FAILED: (
        "Someone tried to sign in as a kiosk with details that did not check "
        "out. No code was issued and no payment was taken."
    ),
    # The connect path logs this type for any non-active kiosk, revoked
    # included, so the sentence must not claim the kiosk was only disabled.
    KIOSK_DISABLED: (
        "A kiosk that is not active tried to connect or issue a code, so it "
        "was refused. No payment was taken."
    ),
    KIOSK_REVOKED: (
        "A revoked kiosk tried to issue a code, so it was refused. "
        "No payment was taken."
    ),
    RATE_LIMITED: (
        "A kiosk asked for codes too quickly, so this request was refused. "
        "No code was issued and no payment was taken."
    ),
    SIGNIN_FAILED: (
        "Someone entered a wrong password for an account in this organisation, "
        "so no session was opened. No payment was taken."
    ),
    TOTP_FAILED: (
        "Someone entered a wrong authenticator code after the password step, "
        "so no session was opened. No payment was taken."
    ),
    CODE_EXPIRED: (
        "A payment code ran out of time on the kiosk screen before anyone "
        "scanned it. No payment was taken."
    ),
    PAYMENT_CANCELLED: (
        "The customer pressed “Not mine” on the phone, so this payment was "
        "cancelled before paying. No payment was taken."
    ),
    KIOSK_CANCELLED: (
        "The kiosk screen cancelled this payment code before it was paid. "
        "No payment was taken."
    ),
    PAYMENT_DECLINED: (
        "The payment gateway declined this payment. No payment was taken."
    ),
}

# The next step depends on what happened. Sign-in failures are an account
# problem; QR and kiosk failures are a kiosk problem. The dashboard shows
# one of these under the plain explanation, never a generic kiosk line on
# a wrong-password event.
ACCOUNT_ADVICE = (
    "If this was you, check your password or recovery codes and try again. "
    "If it was not you, change your password and review your staff."
)
KIOSK_QR_ADVICE = (
    "Check the kiosk screen and the payment code. If the customer still "
    "needs to pay, get a fresh code from the kiosk screen."
)
KIOSK_ADMIN_ADVICE = (
    "Check that the kiosk is active and connected to the right network. "
    "If needed, replace its sign-in code or add the kiosk again on the kiosk page."
)
NEXT_STEPS = {
    SIGNIN_FAILED: ACCOUNT_ADVICE,
    TOTP_FAILED: ACCOUNT_ADVICE,
    BAD_SIGNATURE: KIOSK_QR_ADVICE,
    EXPIRED: KIOSK_QR_ADVICE,
    REPEATED: KIOSK_QR_ADVICE,
    CHANGED: KIOSK_QR_ADVICE,
    UNKNOWN_CODE: KIOSK_QR_ADVICE,
    SECOND_DEVICE: KIOSK_QR_ADVICE,
    INACTIVE_KIOSK: KIOSK_QR_ADVICE,
    CODE_EXPIRED: KIOSK_QR_ADVICE,
    PAYMENT_CANCELLED: KIOSK_QR_ADVICE,
    KIOSK_CANCELLED: KIOSK_QR_ADVICE,
    PAYMENT_DECLINED: KIOSK_QR_ADVICE,
    KIOSK_AUTH_FAILED: KIOSK_ADMIN_ADVICE,
    KIOSK_DISABLED: KIOSK_ADMIN_ADVICE,
    KIOSK_REVOKED: KIOSK_ADMIN_ADVICE,
    RATE_LIMITED: KIOSK_ADMIN_ADVICE,
}
DEFAULT_ADVICE = "Check the kiosk and location, then follow your normal process."


async def _purge(session: AsyncSession, now: datetime) -> None:
    """Retention cleanup, in the caller's transaction.

    Both predicates are indexed (hash expiry, then creation time), so this
    stays cheap on every event write. The caller commits; nothing here
    commits or rolls back on its own.
    """
    await session.execute(
        update(SecurityEvent)
        .where(
            SecurityEvent.source_hash.is_not(None),
            or_(
                SecurityEvent.source_hash_expires_at.is_(None),
                SecurityEvent.source_hash_expires_at <= now,
            ),
        )
        .values(source_hash=None, source_hash_expires_at=None)
    )
    await session.execute(
        delete(SecurityEvent).where(
            SecurityEvent.created_at < now - EVENT_RETENTION
        )
    )


async def log(
    session: AsyncSession, *, type: str, organisation_id: str | None = None,
    kiosk_id_verified: str | None = None, kiosk_id_claimed: str | None = None,
    source_address: str | None = None, secret: str | bytes | None = None,
    now: datetime | date | None = None,
) -> SecurityEvent | None:
    """Write one security event and run the retention cleanup.

    Returns None when the flood cap samples this event away: the
    caller still refuses the attempt exactly as before, only the row
    is not written.

    ``source_address`` is the raw address as the server saw it; it is hashed
    here and never stored. An unusable address still writes the event, with
    no source reference. An address given without a ``secret`` is a
    configuration error and raises ``ValueError`` rather than storing an
    unkeyed hash or silently dropping the reference. ``now`` is injectable
    for tests; a naive value is read as UTC.
    """
    if now is None:
        now = datetime.now(timezone.utc)
    elif isinstance(now, date) and not isinstance(now, datetime):
        now = datetime.combine(now, time.min, tzinfo=timezone.utc)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    else:
        now = now.astimezone(timezone.utc)

    if source_address is not None and source_address.strip() and not secret:
        raise ValueError("a secret is required to log a source address")

    stored_organisation_id = organisation_id[:16] if organisation_id else None
    digest = source_hash(
        secret, stored_organisation_id, source_address, day=now.date()
    )

    # Flood cap, checked before writing. The per-source count keys on
    # the pseudonymous hash; with no usable source it keys on the
    # (verified) organisation, so a sourceless flood against one
    # tenant is still bounded. The per-type ceiling bounds the total
    # write rate whatever the sources are.
    since = now - timedelta(minutes=1)
    per_type = (
        await session.execute(
            select(func.count()).select_from(SecurityEvent).where(
                SecurityEvent.type == type,
                SecurityEvent.created_at > since,
            )
        )
    ).scalar_one()
    if per_type >= EVENT_CAP_PER_TYPE_PER_MINUTE:
        return None
    per_source_stmt = select(func.count()).select_from(SecurityEvent).where(
        SecurityEvent.type == type,
        SecurityEvent.created_at > since,
    )
    if digest is not None:
        per_source_stmt = per_source_stmt.where(
            SecurityEvent.source_hash == digest
        )
    else:
        per_source_stmt = per_source_stmt.where(
            SecurityEvent.source_hash.is_(None),
            SecurityEvent.organisation_id == stored_organisation_id
            if stored_organisation_id is not None
            else SecurityEvent.organisation_id.is_(None),
        )
    per_source = (await session.execute(per_source_stmt)).scalar_one()
    if per_source >= EVENT_CAP_PER_SOURCE_PER_MINUTE:
        return None

    await _purge(session, now)
    event = SecurityEvent(
        id=new_id(),
        organisation_id=stored_organisation_id,
        kiosk_id_verified=kiosk_id_verified,
        # the claim comes from an untrusted payload; the column holds 16 characters
        kiosk_id_claimed=kiosk_id_claimed[:16] if kiosk_id_claimed else None,
        type=type,
        # the deprecated raw-address column is left NULL: never stored
        source_hash=digest,
        source_hash_expires_at=now + HASH_TTL if digest is not None else None,
        created_at=now,
    )
    session.add(event)
    return event


async def log_account(
    session: AsyncSession, *, type: str, user,
    source_address: str | None = None, secret: str | bytes | None = None,
    organisation_id: str | None = None,
) -> None:
    """Log one account event for one organisation, or every organisation of the user."""
    if organisation_id:
        org_ids = [organisation_id]
    elif user is not None:
        org_ids = list(
            (
                await session.execute(
                    select(Membership.organisation_id).where(
                        Membership.user_id == user.id,
                        Membership.deactivated_at.is_(None),
                    )
                )
            ).scalars()
        )
    else:
        org_ids = []
    org_ids = list(dict.fromkeys(org_ids))
    if not org_ids:
        # No organisation to show it to; keep the platform-level event.
        await log(session, type=type, source_address=source_address, secret=secret)
        return
    for org_id in org_ids:
        await log(
            session, type=type, organisation_id=org_id,
            source_address=source_address, secret=secret,
        )
