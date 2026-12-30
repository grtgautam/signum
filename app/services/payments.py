"""Issue, verify, claim and pay (sections 10.1 to 10.3).

The order in `open_address` is the order in the specification and must not be
rearranged: the signature is checked before a single stored field is trusted.
"""

import hmac
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, func, or_, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..ids import new_id, ref, sha256, token
from ..models import (
    Kiosk, Location, Organisation, PaymentRequest, SigningKey, Transaction,
)
from ..security import keys, payload as payload_mod
from ..settings import Settings
from . import events, gateway, kiosk_context
from .kiosks import KioskAuth

MAX_AMOUNT = 99_999_999
MAX_ADDRESS_BYTES = 415
# The currency is pinned server-side. The kiosk screen shows EUR, the
# presets and fixed amount are EUR amounts, and a client-supplied
# currency must never turn a 5.00 EUR code into a 5.00 USD one.
PINNED_CURRENCY = "EUR"
# A claim that has been "paying" for longer than this, measured from
# when the claim was taken (pay_claimed_at), was left behind by a
# crash between the claim and the gateway answer. The claim may then
# be taken again, and the gateway is idempotent by request id, so the
# customer is never charged twice. Measuring from scanned_at instead
# would let a second submit steal a fresh claim whenever the phone
# waited over a minute between scanning and paying.
PAY_CLAIM_LEASE_SECONDS = 60
# How long the phone that cancelled may still see the cancelled page with
# the payment's own details (organisation, amount, plate/order). Cancel
# pulls session_expires_at to the cancel moment, so the grace window runs
# from there; after it the holder gets the plain expired answer, with no
# details, instead of a page that stays readable for as long as the
# cookie survives. Fifteen minutes matches the receipt link's lifetime.
CANCELLED_HOLDER_GRACE_SECONDS = 15 * 60


class IssueError(Exception):
    pass


class DuplicateLiveError(IssueError):
    """A live code for the same context already exists at this location.

    Carries only what the kiosk screen needs for its warning: the
    existing code's reference and state. The customer may confirm and
    issue anyway (``confirm_duplicate``), for example when the first
    code is on another kiosk and genuinely a second payment.
    """

    def __init__(self, existing: PaymentRequest):
        super().__init__(
            "A live code for this plate/order already exists. "
            "Check it is not the same payment before issuing another."
        )
        self.existing_ref = existing.ref
        self.existing_status = existing.status
        self.existing_request_id = existing.id


class IdempotencyConflictError(IssueError):
    """The same idempotency key was reused with different details."""


@dataclass(frozen=True)
class Issued:
    request: PaymentRequest
    address: str
    payload: str
    # True when an idempotency-key retry returned the original code
    # instead of issuing a new one.
    replayed: bool = False


def address_for(base_url: str, payload: str, signature: bytes) -> str:
    # Build the /pay/<payload>.<signature> address for a signed code.
    return (
        f"{base_url.rstrip('/')}/pay/"
        f"{payload_mod.b64e(payload.encode())}.{payload_mod.b64e(signature)}"
    )


def _pinned_description(kiosk, amount_minor, description, snapshot):
    """The description the server stores, whatever the client sent.

    Staff-configured words win: a fixed kiosk always uses its fixed
    label, and a preset amount uses that preset's label. With a
    context (plate/order/table) and no staff label, the description
    is the server-built context summary, so a client cannot dress a
    code up as something else on the phone. Only a free keypad amount
    with no context keeps the customer-typed reason, which is the
    feature that field exists for.
    """
    if description and description.lower().startswith("decline"):
        return description
    if kiosk.amount_mode == "fixed":
        return (kiosk.fixed_label or "").strip()[:80] or None
    presets = kiosk.amount_presets or []
    for preset in presets:
        if not isinstance(preset, dict):
            continue
        label = str(preset.get("label") or "").strip()[:80]
        if label and preset.get("amount_minor") == amount_minor \
                and description == label:
            return label
    if snapshot is not None:
        # Not a staff preset label (checked above): the server-built
        # summary replaces whatever the client sent.
        return f"{snapshot.context_label} {snapshot.display_value}"[:80]
    return description


def _matched_preset_duration(kiosk, amount_minor, description) -> int | None:
    """Duration of the preset this issue exactly matches, or None.

    Exact label + amount only: a typed amount that happens to equal a
    preset price, or the same label at another price, buys no timed
    validity. Settings refuse the same label + amount with differing
    durations; a hand-edited preset list that still contains such a
    pair is ambiguous, so it snapshots no duration rather than
    guessing one.
    """
    if kiosk.amount_mode == "fixed" or not description:
        return None
    found: set[int | None] = set()
    for preset in kiosk.amount_presets or []:
        if not isinstance(preset, dict):
            continue
        label = str(preset.get("label") or "").strip()[:80]
        if not label or label != description \
                or preset.get("amount_minor") != amount_minor:
            continue
        duration = preset.get("duration_minutes")
        if isinstance(duration, bool) or not isinstance(duration, int) \
                or not 1 <= duration <= 43200:
            duration = None
        found.add(duration)
    if len(found) != 1:
        return None
    return found.pop()


def _valid_until(paid_at, duration_minutes) -> datetime | None:
    """Single-payment validity end: paid time + snapshotted duration."""
    if paid_at is None or not duration_minutes:
        return None
    if paid_at.tzinfo is None:
        paid_at = paid_at.replace(tzinfo=timezone.utc)
    return paid_at + timedelta(minutes=duration_minutes)


def _issued_from_row(row: PaymentRequest, settings: Settings, *, replayed: bool) -> Issued:
    """Rebuild the address of an already-issued code (idempotent replay)."""
    payload = payload_mod.build(
        org_id=row.organisation_id, kiosk_id=row.kiosk_id,
        amount_minor=row.amount_minor, currency=row.currency,
        iat=int(row.issued_at.timestamp()), exp=int(row.expires_at.timestamp()),
        nonce=row.nonce, key_id=row.key_id,
    )
    address = address_for(settings.app_base_url, payload, row.signature or b"")
    return Issued(request=row, address=address, payload=payload, replayed=replayed)


async def _find_idempotent(session, kiosk_id, key_hash):
    # Find the row already issued with this kiosk and idempotency key.
    return (
        await session.execute(
            select(PaymentRequest).where(
                PaymentRequest.kiosk_id == kiosk_id,
                PaymentRequest.issue_idempotency_key_hash == key_hash,
            )
        )
    ).scalar_one_or_none()


def _check_replay_matches(row, *, amount_minor, description, snapshot):
    # Refuse a retry whose details differ from the first request.
    same_context = (
        (row.context_type, row.context_value)
        == (snapshot.context_type, snapshot.context_value)
        if snapshot is not None
        else row.context_type is None
    )
    if row.amount_minor != amount_minor or row.description != description \
            or row.currency != PINNED_CURRENCY or not same_context:
        raise IdempotencyConflictError(
            "This request was already used with different details. "
            "Start again to issue a new code."
        )


async def _replay(session, existing, settings, *, amount_minor, description, snapshot):
    """Return the original code for an idempotency-key retry.

    The row is refreshed and expunged before the rollback that
    releases the advisory lock, so the caller can still read its
    fields afterwards.
    """
    _check_replay_matches(
        existing, amount_minor=amount_minor,
        description=description, snapshot=snapshot,
    )
    await session.refresh(existing)
    session.expunge(existing)
    issued = _issued_from_row(existing, settings, replayed=True)
    await session.rollback()
    return issued


async def issue(
    session: AsyncSession, auth: KioskAuth, *, amount_minor: int, currency: str,
    description: str | None, settings: Settings, context_value: str | None = None,
    idempotency_key: str | None = None, confirm_duplicate: bool = False,
) -> Issued:
    """Issue one code. Raises kiosk_context.ContextError (answer 400, no row
    written) when the kiosk asks for a context value that is missing or
    invalid; IssueError covers the other refusals (answer 409).

    Currency and description are pinned server-side (see
    ``_pinned_description``): a client currency other than EUR is
    refused, never stored. With an ``idempotency_key`` a retry of the
    same request returns the original code instead of a second live
    one; reusing the key with different details is a conflict. A live
    code for the same context at the same location blocks the
    issue with ``DuplicateLiveError`` unless ``confirm_duplicate``.
    The same plate or order at another location is a different
    payment (a second car park, a second cafe), never a duplicate.
    """
    kiosk, location, organisation = auth.kiosk, auth.location, auth.organisation
    if kiosk.status != "active":
        raise IssueError("This kiosk is not active. Ask an administrator to check its status in the dashboard.")
    if location.status != "active":
        raise IssueError("This location is inactive.")
    if organisation.status == "closed":
        raise IssueError("This shop is closed.")
    if organisation.status != "active":
        raise IssueError("This organisation is suspended.")
    if not 1 <= amount_minor <= MAX_AMOUNT:
        raise IssueError("The amount must be between 0.01 and 999999.99.")
    if currency != PINNED_CURRENCY:
        raise IssueError("This kiosk charges in euros.")
    description = (description or "").strip()[:80] or None

    # Context is checked before anything is signed or written, so a missing
    # or invalid value leaves no row behind. The snapshot is database only;
    # the payload below stays nine fields. With the emergency flag off this
    # returns None and the supplied value is discarded.
    snapshot = kiosk_context.snapshot_for_kiosk(
        kiosk, context_value, enabled=settings.feature_kiosk_context
    )
    description = _pinned_description(kiosk, amount_minor, description, snapshot)
    # Timed-preset snapshot (staff check). The decline test wording is
    # not a preset label, so it matches nothing and stays untimed.
    duration_minutes = _matched_preset_duration(kiosk, amount_minor, description)
    grace_minutes = (
        10 if duration_minutes is not None and snapshot is not None
        and snapshot.context_type == "parking_plate" else 0
    )

    key_hash = sha256(idempotency_key) if idempotency_key else None
    if key_hash is not None:
        # Serialise same-key issues on this kiosk so a concurrent
        # retry waits, then replays the winner's code below instead
        # of racing it to the unique index. The index remains the
        # backstop. Lock order is always key, then context.
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(CAST(:k AS text)))"),
            {"k": f"signum-idem-{kiosk.id}-{key_hash.hex()}"},
        )
        existing = await _find_idempotent(session, kiosk.id, key_hash)
        if existing is not None:
            return await _replay(
                session, existing, settings, amount_minor=amount_minor,
                description=description, snapshot=snapshot,
            )

    if snapshot is not None and not confirm_duplicate:
        # Serialise same-context issues at this location so two
        # kiosks there cannot both pass the duplicate check at once.
        # The lock is transaction-scoped and released by the commit
        # (or the rollback on refusal) below.
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(CAST(:k AS text)))"),
            {"k": f"signum-issue-{organisation.id}-{location.id}-"
                  f"{snapshot.context_type}-{snapshot.context_value.upper()}"},
        )
        # A replay may have landed while waiting for the lock.
        if key_hash is not None:
            existing = await _find_idempotent(session, kiosk.id, key_hash)
            if existing is not None:
                return await _replay(
                    session, existing, settings, amount_minor=amount_minor,
                    description=description, snapshot=snapshot,
                )
        live = (
            await session.execute(
                select(PaymentRequest)
                .join(Kiosk, Kiosk.id == PaymentRequest.kiosk_id)
                .where(
                    PaymentRequest.organisation_id == organisation.id,
                    Kiosk.location_id == location.id,
                    PaymentRequest.context_type == snapshot.context_type,
                    func.upper(PaymentRequest.context_value)
                    == snapshot.context_value.upper(),
                    or_(
                        and_(
                            PaymentRequest.status == "issued",
                            PaymentRequest.expires_at > func.now(),
                        ),
                        and_(
                            PaymentRequest.status.in_(("scanned", "paying")),
                            PaymentRequest.session_expires_at > func.now(),
                        ),
                    ),
                ).order_by(PaymentRequest.issued_at.desc())
            )
        ).scalars().first()
        if live is not None:
            # Build the error before rollback expires the row.
            error = DuplicateLiveError(live)
            await session.rollback()
            raise error

    signing_key = await session.get(SigningKey, organisation.signing_key_id)
    if signing_key is None:
        raise IssueError("This organisation has no signing key.")
    private_der = keys.decrypt(signing_key.private_key_enc, settings.kek)

    issued_at = int(time.time())
    expires_at = issued_at + settings.qr_ttl_seconds
    nonce = token(16)
    payload = payload_mod.build(
        org_id=organisation.id, kiosk_id=kiosk.id, amount_minor=amount_minor,
        currency=PINNED_CURRENCY, iat=issued_at, exp=expires_at, nonce=nonce,
        key_id=signing_key.key_id,
    )
    signature = keys.sign(private_der, payload.encode())
    address = address_for(settings.app_base_url, payload, signature)
    if len(address.encode()) > MAX_ADDRESS_BYTES:  # NFR-02
        raise IssueError("The payment address is too long for this configuration.")

    request = PaymentRequest(
        id=new_id(), organisation_id=organisation.id, kiosk_id=kiosk.id, ref=ref(),
        description=description, amount_minor=amount_minor,
        currency=PINNED_CURRENCY, nonce=nonce,
        signature=signature, key_id=signing_key.key_id,
        issued_at=datetime.fromtimestamp(issued_at, tz=timezone.utc),
        expires_at=datetime.fromtimestamp(expires_at, tz=timezone.utc),
        status="issued",
        context_type=snapshot.context_type if snapshot else None,
        context_label=snapshot.context_label if snapshot else None,
        context_value=snapshot.context_value if snapshot else None,
        duration_minutes=duration_minutes,
        grace_minutes_snapshot=grace_minutes,
        issue_idempotency_key_hash=key_hash,
    )
    session.add(request)
    try:
        await session.commit()  # the row exists before the address is shown (10.1 step 9)
    except IntegrityError:
        # A concurrent retry with the same idempotency key won the
        # unique index; return its code instead of a second one.
        await session.rollback()
        if key_hash is None:
            raise
        existing = await _find_idempotent(session, kiosk.id, key_hash)
        if existing is None:
            raise
        _check_replay_matches(
            existing, amount_minor=amount_minor,
            description=description, snapshot=snapshot,
        )
        return _issued_from_row(existing, settings, replayed=True)
    return Issued(request=request, address=address, payload=payload)


@dataclass(frozen=True)
class Refusal:
    # ``reason`` is the long-standing coarse code (the X-Refusal-Reason
    # header and the security-event vocabulary). ``detail`` splits the
    # customer-facing copy where one coarse code used to cover several
    # different situations: a second phone, an already-paid code and a
    # declined code all stay "used" coarsely, but the person holding the
    # phone is told which one happened. The detail is only ever derived
    # after the signature and the stored row have been verified, or from
    # the payment-session cookie itself, so it is not a public oracle:
    # without a genuine signed address or the session cookie there is
    # nothing to ask about.
    reason: str
    detail: str = ""

    @property
    def detail_or_reason(self) -> str:
        # The specific refusal detail, or the coarse reason.
        return self.detail or self.reason


@dataclass(frozen=True)
class Accepted:
    request_id: str
    session_token: str


def _same_phone(request: PaymentRequest, session_token: str | None) -> bool:
    """True when this browser already holds the session of this very code."""
    if not session_token or request.session_token_hash is None:
        return False
    return hmac.compare_digest(sha256(session_token), request.session_token_hash)


def _is_cancelled(request: PaymentRequest) -> bool:
    """Cancelled by the phone holder or the kiosk.

    New rows carry cancelled_at; older rows encode a phone cancel as
    "expired" with a scan time, which is still recognised.
    """
    if request.cancelled_at is not None:
        return True
    return request.status == "expired" and request.scanned_at is not None


def _session_timed_out(request: PaymentRequest) -> bool:
    """True when a scanned code's payment session has run out.

    The QR window and the payment session are different clocks: the code
    lasts 90 seconds on the kiosk screen, the session on the phone that
    scanned it lasts longer. A missing session expiry on a scanned row is
    treated as timed out, never as open-ended.
    """
    expires_at = request.session_expires_at
    if expires_at is None:
        return True
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return expires_at <= datetime.now(timezone.utc)


async def open_address(
    session: AsyncSession, *, payload_b64: str, signature_b64: str, source_address: str | None,
    settings: Settings, session_token: str | None = None,
) -> Accepted | Refusal:
    # 1. decode the two segments
    try:
        raw = payload_mod.b64d(payload_b64)
    except (ValueError, TypeError):
        await events.log(session, type=events.BAD_SIGNATURE, source_address=source_address, secret=settings.session_secret)
        await session.commit()
        return Refusal("bad-signature")
    try:
        signature = payload_mod.b64d(signature_b64)
    except (ValueError, TypeError):
        signature = b""
    if len(signature) != 64:
        await events.log(session, type=events.BAD_SIGNATURE, source_address=source_address, secret=settings.session_secret)
        await session.commit()
        return Refusal("bad-signature")

    # 2. parse only to find which key to use, and only for that
    try:
        parsed = payload_mod.parse(raw)
    except payload_mod.PayloadError:
        await events.log(session, type=events.BAD_SIGNATURE, source_address=source_address, secret=settings.session_secret)
        await session.commit()
        return Refusal("bad-signature")

    signing_key = (
        await session.execute(
            select(SigningKey).where(
                SigningKey.key_id == parsed.key_id,
                SigningKey.organisation_id == parsed.org_id,
            )
        )
    ).scalar_one_or_none()
    if signing_key is None:
        await events.log(session, type=events.BAD_SIGNATURE, kiosk_id_claimed=parsed.kiosk_id,
                         source_address=source_address, secret=settings.session_secret)
        await session.commit()
        return Refusal("bad-signature")

    # 3. the signature, over the exact bytes received
    if not keys.verify(signing_key.public_key, raw, signature):
        # No organisation attribution: the org id in a payload whose
        # signature failed is only a claim, and crediting the event
        # (and its source reference) to that tenant would let anyone
        # flood a chosen shop's security log with forged codes.
        await events.log(session, type=events.BAD_SIGNATURE,
                         kiosk_id_claimed=parsed.kiosk_id, source_address=source_address, secret=settings.session_secret)
        await session.commit()
        return Refusal("bad-signature")

    # from here the fields may be read
    organisation = await session.get(Organisation, parsed.org_id)
    kiosk = (
        await session.execute(
            select(Kiosk).where(Kiosk.id == parsed.kiosk_id, Kiosk.organisation_id == parsed.org_id)
        )
    ).scalar_one_or_none()

    # 5. the stored request, by nonce and organisation
    request = (
        await session.execute(
            select(PaymentRequest).where(
                PaymentRequest.nonce == parsed.nonce,
                PaymentRequest.organisation_id == parsed.org_id,
            )
        )
    ).scalar_one_or_none()
    if request is None:
        await events.log(session, type=events.UNKNOWN_CODE, organisation_id=parsed.org_id,
                         kiosk_id_claimed=parsed.kiosk_id, source_address=source_address, secret=settings.session_secret)
        await session.commit()
        return Refusal("unknown")

    # 6. the signed fields must equal the stored row
    stored_matches = (
        request.kiosk_id == parsed.kiosk_id
        and request.amount_minor == parsed.amount_minor
        and request.currency == parsed.currency
        and int(request.expires_at.timestamp()) == parsed.exp
        and request.key_id == parsed.key_id
    )
    if not stored_matches:
        await events.log(session, type=events.CHANGED, organisation_id=parsed.org_id,
                         kiosk_id_verified=request.kiosk_id, source_address=source_address, secret=settings.session_secret)
        await session.commit()
        return Refusal("changed")

    # 7. every party must still be active
    location = await session.get(Location, kiosk.location_id) if kiosk else None
    if (
        organisation is None or organisation.status != "active"
        or kiosk is None or kiosk.status != "active"
        or location is None or location.status != "active"
    ):
        kind = events.INACTIVE_KIOSK
        await events.log(session, type=kind, organisation_id=parsed.org_id,
                         kiosk_id_verified=request.kiosk_id, source_address=source_address, secret=settings.session_secret)
        await session.commit()
        if organisation is not None and organisation.status == "closed":
            return Refusal("closed")
        return Refusal("inactive")

    # 7b. a code that already reached a final state says which one, instead
    # of one vague "already used" for everything. This runs before the QR
    # expiry check: a code that was paid and is scanned again after its
    # 90 seconds is already paid, not merely expired.
    if request.status == "paid":
        return Refusal("used", "already-paid")
    if request.status == "declined":
        return Refusal("used", "already-declined")
    if _is_cancelled(request):
        return Refusal("cancelled", "cancelled")
    if request.status in ("scanned", "paying"):
        if _session_timed_out(request):
            return Refusal("session-timeout", "session-timeout")
        # One phone, not two. The phone that scanned first keeps its
        # session and may reopen the page until it pays -- including
        # after the 90-second QR window, because its payment session
        # is the longer clock and reopening the same address is how a
        # phone that lost the page gets back to it. Any other browser
        # is refused; after the QR window it is told only "expired".
        if _same_phone(request, session_token):
            return Accepted(request_id=request.id, session_token=session_token or "")
        if int(time.time()) > parsed.exp:
            return Refusal("expired")
        await events.log(
            session, type=events.SECOND_DEVICE, organisation_id=parsed.org_id,
            kiosk_id_verified=request.kiosk_id, source_address=source_address, secret=settings.session_secret,
        )
        await session.commit()
        return Refusal("used", "second-phone")

    # 8. expiry (an unscanned code past its QR window)
    if int(time.time()) > parsed.exp:
        await session.execute(
            update(PaymentRequest)
            .where(PaymentRequest.id == request.id, PaymentRequest.status == "issued")
            .values(status="expired")
            .execution_options(synchronize_session=False)
        )
        await events.log(session, type=events.EXPIRED, organisation_id=parsed.org_id,
                         kiosk_id_verified=request.kiosk_id, source_address=source_address, secret=settings.session_secret)
        await session.commit()
        return Refusal("expired")

    # 9. consume the nonce in one conditional update, and open the session
    session_token = token(32)
    now = datetime.now(timezone.utc)
    won = (
        await session.execute(
            update(PaymentRequest)
            .where(
                PaymentRequest.id == request.id,
                PaymentRequest.status == "issued",
                PaymentRequest.expires_at > func.now(),
            )
            .values(
                status="scanned",
                scanned_at=func.now(),
                session_token_hash=sha256(session_token),
                session_expires_at=now + timedelta(seconds=settings.payment_session_ttl_seconds),
            )
            .returning(PaymentRequest.id)
            .execution_options(synchronize_session=False)
        )
    ).scalar_one_or_none()

    if won is None:
        # Lost a race with another scan, a payment or a cancellation.
        # Re-read the row so the copy names what actually happened.
        current = (
            await session.execute(
                select(PaymentRequest.status, PaymentRequest.scanned_at,
                       PaymentRequest.cancelled_at).where(
                    PaymentRequest.id == request.id
                )
            )
        ).one_or_none()
        await events.log(session, type=events.REPEATED, organisation_id=parsed.org_id,
                         kiosk_id_verified=request.kiosk_id, source_address=source_address, secret=settings.session_secret)
        await session.commit()
        status = current[0] if current else None
        if status == "paid":
            return Refusal("used", "already-paid")
        if status == "declined":
            return Refusal("used", "already-declined")
        if current is not None and (current[2] is not None
                                    or (status == "expired" and current[1] is not None)):
            return Refusal("cancelled", "cancelled")
        if status == "expired":
            return Refusal("expired")
        return Refusal("used", "second-phone")

    await session.commit()
    return Accepted(request_id=request.id, session_token=session_token)


async def session_request(session: AsyncSession, session_token: str | None) -> PaymentRequest | None:
    # The live scanned or paying request for this payment-session cookie.
    if not session_token:
        return None
    return (
        await session.execute(
            select(PaymentRequest).where(
                PaymentRequest.session_token_hash == sha256(session_token),
                PaymentRequest.status.in_(("scanned", "paying")),
                PaymentRequest.session_expires_at > func.now(),
            )
        )
    ).scalar_one_or_none()


async def holder_request(session: AsyncSession, session_token: str | None) -> PaymentRequest | None:
    """The row this browser's payment-session cookie belongs to, any state.

    ``session_request`` answers "may this browser still pay?"; this answers
    "which payment was this browser holding?" so the phone can be told
    *why* it cannot pay any more (cancelled, already paid, timed out)
    instead of one vague message. Only the holder of the unguessable
    session token can learn this: a missing or wrong token finds nothing,
    exactly like a token that never existed.
    """
    if not session_token:
        return None
    return (
        await session.execute(
            select(PaymentRequest).where(
                PaymentRequest.session_token_hash == sha256(session_token)
            ).execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()


def holder_detail(request: PaymentRequest | None) -> str | None:
    """Why the holder of this session cannot pay, or None if it still can.

    One vocabulary shared by the session page, the pay submit and the
    cancel endpoint, so the three can never contradict each other.
    """
    if request is None:
        return None
    if request.status == "paid":
        return "already-paid"
    if request.status == "declined":
        return "already-declined"
    if _is_cancelled(request):
        # Cancelled, but the detailed cancelled page is only for a short
        # grace window after the cancel. Later the holder is told only
        # that it expired, so the plate/order and amount do not stay
        # readable indefinitely through a kept cookie.
        cancelled_at = request.cancelled_at or request.session_expires_at
        if cancelled_at is not None:
            if cancelled_at.tzinfo is None:
                cancelled_at = cancelled_at.replace(tzinfo=timezone.utc)
            grace_end = cancelled_at + timedelta(
                seconds=CANCELLED_HOLDER_GRACE_SECONDS
            )
            if datetime.now(timezone.utc) <= grace_end:
                return "cancelled"
        return "expired"
    if request.status == "expired":
        return "expired"
    if request.status in ("scanned", "paying") and _session_timed_out(request):
        return "session-timeout"
    if request.status == "paying":
        return "already-started"
    return None


@dataclass(frozen=True)
class CancelOutcome:
    # cancelled | already-cancelled | already-paid | already-declined |
    # already-started | session-timeout | unknown
    kind: str
    request: PaymentRequest | None = None


async def cancel_session(session: AsyncSession, session_token: str | None) -> CancelOutcome:
    """Kill a scanned-but-unpaid payment at the holder's request.

    "This is not mine" on the phone: the wrong plate, order or table was
    entered on the kiosk, so the payable session must die at once instead
    of staying live until it times out. No new status: the row
    becomes "expired" with cancelled_at set (the state the kiosk screen already
    reacts to, so its poll leaves the scanned screen and clears for the
    next customer) with its session expiry pulled to now. The session
    token hash and scan time stay, which is what lets a repeat cancel
    from the same phone answer "already cancelled" (idempotent, within
    the holder grace window in ``holder_detail``) and lets a later pay
    attempt from that phone be told it was cancelled. No
    transaction row is written and no money moves.

    Only the holder can cancel: the row is found by the hash of the
    session cookie, and the conditional update repeats that hash, the
    "scanned" status and a live session, so a second device (no cookie,
    or another code's cookie), a forged cookie, and a payment that has
    already claimed the row ("paying") can never cancel it. The claim in
    ``pay`` and this update race on the same status, so exactly one of
    pay and cancel wins.
    """
    request = await holder_request(session, session_token)
    if request is None:
        return CancelOutcome(kind="unknown")
    detail = holder_detail(request)
    if detail == "cancelled":
        return CancelOutcome(kind="already-cancelled", request=request)
    if detail is not None:
        return CancelOutcome(kind=detail, request=request)

    won = (
        await session.execute(
            update(PaymentRequest)
            .where(
                PaymentRequest.id == request.id,
                PaymentRequest.status == "scanned",
                PaymentRequest.session_token_hash == sha256(session_token or ""),
                PaymentRequest.session_expires_at > func.now(),
            )
            .values(status="expired", session_expires_at=func.now(),
                    cancelled_at=func.now())
            .returning(PaymentRequest.id)
            .execution_options(synchronize_session=False)
        )
    ).scalar_one_or_none()
    await session.commit()
    if won is not None:
        # Refresh the copy the caller renders from (status, session expiry).
        await session.refresh(request)
        return CancelOutcome(kind="cancelled", request=request)

    # Lost a race with pay, a timeout or another cancel: report the
    # state that actually won, in the same vocabulary.
    current = await holder_request(session, session_token)
    detail = holder_detail(current)
    if detail == "cancelled":
        return CancelOutcome(kind="already-cancelled", request=current)
    return CancelOutcome(kind=detail or "unknown", request=current)


async def cancel_by_kiosk(
    session: AsyncSession, auth: KioskAuth, request_id: str
) -> CancelOutcome:
    """Cancel a live code at the kiosk's request (Back on the screen).

    Authenticated by the kiosk credential and scoped to that kiosk's
    own codes: another kiosk's code is "unknown", exactly like a code
    that never existed. The conditional update races the phone scan
    and the pay claim on the same status, so exactly one wins:

    - "issued" (nobody scanned) or "scanned" (scanned, not yet paying)
      becomes cancelled; a phone holding the session is then told it
      was cancelled and cannot pay.
    - "paying" is already-started: the claim holder may be at the
      gateway, so the kiosk must keep showing that payment, never
      clear it as if nothing happened.
    - paid/declined/already-cancelled/expired report their state.
    """
    row = (
        await session.execute(
            select(PaymentRequest).where(
                PaymentRequest.id == request_id,
                PaymentRequest.kiosk_id == auth.kiosk.id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        return CancelOutcome(kind="unknown")
    if _is_cancelled(row):
        return CancelOutcome(kind="already-cancelled", request=row)
    if row.status == "paid":
        return CancelOutcome(kind="already-paid", request=row)
    if row.status == "declined":
        return CancelOutcome(kind="already-declined", request=row)
    if row.status == "paying":
        # A timed-out session can no longer pay; anything else is live.
        if _session_timed_out(row):
            return CancelOutcome(kind="session-timeout", request=row)
        return CancelOutcome(kind="already-started", request=row)
    if row.status == "expired":
        return CancelOutcome(kind="expired", request=row)
    if row.status == "scanned" and _session_timed_out(row):
        return CancelOutcome(kind="session-timeout", request=row)

    won = (
        await session.execute(
            update(PaymentRequest)
            .where(
                PaymentRequest.id == row.id,
                PaymentRequest.kiosk_id == auth.kiosk.id,
                or_(
                    and_(
                        PaymentRequest.status == "issued",
                        PaymentRequest.expires_at > func.now(),
                    ),
                    and_(
                        PaymentRequest.status == "scanned",
                        PaymentRequest.session_expires_at > func.now(),
                    ),
                ),
            )
            .values(status="expired", cancelled_at=func.now(),
                    session_expires_at=func.now())
            .returning(PaymentRequest.id)
            .execution_options(synchronize_session=False)
        )
    ).scalar_one_or_none()
    await session.commit()
    if won is not None:
        await session.refresh(row)
        return CancelOutcome(kind="cancelled", request=row)

    # Lost a race with a scan, a pay claim, a phone cancel or expiry:
    # report the state that actually won.
    current = (
        await session.execute(
            select(PaymentRequest).where(
                PaymentRequest.id == request_id,
                PaymentRequest.kiosk_id == auth.kiosk.id,
            ).execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if current is None:
        return CancelOutcome(kind="unknown")
    if _is_cancelled(current):
        return CancelOutcome(kind="already-cancelled", request=current)
    if current.status == "paid":
        return CancelOutcome(kind="already-paid", request=current)
    if current.status == "declined":
        return CancelOutcome(kind="already-declined", request=current)
    if current.status == "paying" and not _session_timed_out(current):
        return CancelOutcome(kind="already-started", request=current)
    if current.status in ("scanned", "paying") and _session_timed_out(current):
        return CancelOutcome(kind="session-timeout", request=current)
    if current.status == "expired":
        return CancelOutcome(kind="expired", request=current)
    # Scanned in the race window and still live: it was scanned after
    # our read but before our update, and the update's scanned arm
    # requires a live session, so this is the one state left.
    return CancelOutcome(kind="already-started", request=current)


@dataclass(frozen=True)
class PayOutcome:
    kind: str            # paid | declined | already
    request_id: str
    reference: str | None = None
    transaction_status: str | None = None


async def pay(
    session: AsyncSession, request: PaymentRequest,
    session_token: str | None = None,
) -> PayOutcome:
    """Claim, charge once, record. The claim comes before the gateway call.

    The claim is one conditional update that rechecks everything at
    claim time, not at page-load time: the payment session is still
    live and (when the caller passes it) still held by this browser,
    and the organisation, location and kiosk are still active. It
    stamps pay_claimed_at and a claim-token hash; the reclaim lease
    runs from that stamp, so a fresh claim can never be stolen just
    because the phone scanned minutes earlier. Only the claim-token
    holder finalises or releases the claim.

    Amount, currency and description charged are re-read from the
    stored row after the claim, never taken from the caller's copy.
    A transaction row that already exists (a crash after recording,
    or a reclaimed lease whose first holder did record) is returned
    as the outcome instead of charging again; the gateway itself is
    idempotent by request id for the crash-before-recording case.
    """
    request_id = request.id  # expire_all below must not lazy-load it
    claim_token = token(32)
    claim_hash = sha256(claim_token)
    lease = func.now() - timedelta(seconds=PAY_CLAIM_LEASE_SECONDS)
    conditions = [
        PaymentRequest.id == request_id,
        PaymentRequest.session_expires_at > func.now(),
        PaymentRequest.cancelled_at.is_(None),
        or_(
            PaymentRequest.status == "scanned",
            and_(
                PaymentRequest.status == "paying",
                or_(
                    # Legacy rows claimed before pay_claimed_at existed
                    # (the migration backfills them; a NULL here is a
                    # claim nobody stamped, treated as abandoned).
                    PaymentRequest.pay_claimed_at.is_(None),
                    PaymentRequest.pay_claimed_at < lease,
                ),
            ),
        ),
        # Organisation, kiosk and location rechecked in the same
        # statement, so a suspension between page load and Pay wins.
        select(Organisation.id).where(
            Organisation.id == PaymentRequest.organisation_id,
            Organisation.status == "active",
        ).exists(),
        select(Kiosk.id).where(
            Kiosk.id == PaymentRequest.kiosk_id,
            Kiosk.status == "active",
        ).exists(),
        select(Location.id).join(
            Kiosk, Kiosk.location_id == Location.id
        ).where(
            Kiosk.id == PaymentRequest.kiosk_id,
            Location.status == "active",
        ).exists(),
    ]
    if session_token is not None:
        conditions.append(
            PaymentRequest.session_token_hash == sha256(session_token)
        )
    won = (
        await session.execute(
            update(PaymentRequest)
            .where(*conditions)
            .values(status="paying", pay_claimed_at=func.now(),
                    pay_claim_token_hash=claim_hash)
            .returning(PaymentRequest.id)
            .execution_options(synchronize_session=False)
        )
    ).scalar_one_or_none()
    await session.commit()

    if won is None:
        existing = await transaction_of(session, request_id)
        if existing is not None:
            return PayOutcome(
                kind="paid" if existing.status == "approved" else "declined",
                request_id=request_id, reference=existing.reference,
                transaction_status=existing.status,
            )
        current = (
            await session.execute(
                select(PaymentRequest.status).where(
                    PaymentRequest.id == request_id
                )
            )
        ).scalar_one_or_none()
        return PayOutcome(kind="already", request_id=request_id,
                          transaction_status=current)

    # Charge the stored row's pinned values, re-read after the claim
    # (populate_existing, so other objects in the caller's session --
    # a seed script reusing its kiosk -- are not expired under it).
    stored = (
        await session.execute(
            select(PaymentRequest)
            .where(PaymentRequest.id == request_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    amount_minor = stored.amount_minor
    currency = stored.currency
    description = stored.description
    duration_minutes = stored.duration_minutes

    # A recorded transaction means a previous claim already charged
    # and recorded; never charge again.
    existing = await transaction_of(session, request_id)
    if existing is not None:
        final = "paid" if existing.status == "approved" else "declined"
        # Reclaim after a crash that recorded the transaction but not
        # the final state. valid_until derives from the recorded paid
        # time, so reclaiming again computes the same value.
        await session.execute(
            update(PaymentRequest)
            .where(PaymentRequest.id == request_id,
                   PaymentRequest.status == "paying",
                   PaymentRequest.pay_claim_token_hash == claim_hash)
            .values(
                status=final,
                valid_until=(
                    _valid_until(existing.created_at, duration_minutes)
                    if final == "paid" else None
                ),
            )
            .execution_options(synchronize_session=False)
        )
        await session.commit()
        return PayOutcome(kind=final, request_id=request_id,
                          reference=existing.reference,
                          transaction_status=existing.status)

    try:
        charge = await gateway.charge(
            request_id=request_id, amount_minor=amount_minor,
            currency=currency, description=description,
        )
    except Exception:
        # Never leave the row in "paying": release our claim (only
        # ours) so a retry can run.
        await session.rollback()
        await session.execute(
            update(PaymentRequest)
            .where(PaymentRequest.id == request_id,
                   PaymentRequest.status == "paying",
                   PaymentRequest.pay_claim_token_hash == claim_hash)
            .values(status="scanned", pay_claimed_at=None,
                    pay_claim_token_hash=None)
            .execution_options(synchronize_session=False)
        )
        await session.commit()
        raise
    final = "paid" if charge.approved else "declined"
    paid_at = datetime.now(timezone.utc)
    session.add(
        Transaction(
            id=new_id(), payment_request_id=request_id,
            reference=charge.reference,
            status="approved" if charge.approved else "declined",
            amount_minor=amount_minor,
            created_at=paid_at,
        )
    )
    try:
        # Finalise only if this claim still owns the row. If the
        # lease expired mid-charge and another claim took over, the
        # unique transaction index is the second lock: exactly one
        # transaction row can ever be recorded.
        finalised = (
            await session.execute(
                update(PaymentRequest)
                .where(PaymentRequest.id == request_id,
                       PaymentRequest.status == "paying",
                       PaymentRequest.pay_claim_token_hash == claim_hash)
                .values(
                    status=final,
                    valid_until=(
                        _valid_until(paid_at, duration_minutes)
                        if final == "paid" else None
                    ),
                )
                .returning(PaymentRequest.id)
                .execution_options(synchronize_session=False)
            )
        ).scalar_one_or_none()
        if finalised is None:
            await session.rollback()
            existing = await transaction_of(session, request_id)
            if existing is not None:
                return PayOutcome(
                    kind="paid" if existing.status == "approved" else "declined",
                    request_id=request_id, reference=existing.reference,
                    transaction_status=existing.status,
                )
            return PayOutcome(kind="already", request_id=request_id,
                              transaction_status="paying")
        await session.commit()
    except IntegrityError:
        # The other claim recorded its transaction first; that is the
        # outcome, and no second charge is recorded.
        await session.rollback()
        existing = await transaction_of(session, request_id)
        if existing is not None:
            return PayOutcome(
                kind="paid" if existing.status == "approved" else "declined",
                request_id=request_id, reference=existing.reference,
                transaction_status=existing.status,
            )
        raise
    return PayOutcome(kind=final, request_id=request_id,
                      reference=charge.reference,
                      transaction_status="approved" if charge.approved else "declined")


async def transaction_of(session: AsyncSession, request_id: str) -> Transaction | None:
    # The transaction row of a payment request, or None.
    return (
        await session.execute(
            select(Transaction).where(Transaction.payment_request_id == request_id)
        )
    ).scalar_one_or_none()
