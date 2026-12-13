"""Issue, verify, claim and pay (sections 10.1 to 10.3).

The order in `open_address` is the order in the specification and must not be
rearranged: the signature is checked before a single stored field is trusted.
"""

import hmac
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..ids import new_id, ref, sha256, token
from ..models import (
    Kiosk, Location, Organisation, PaymentRequest, SigningKey, Transaction,
)
from ..security import keys, payload as payload_mod
from ..settings import Settings
from . import events, gateway
from .kiosks import KioskAuth

MAX_AMOUNT = 99_999_999
MAX_ADDRESS_BYTES = 415
# A row that has been "paying" for longer than this was left behind by a crash
# between the claim and the gateway answer. The claim may be taken again, and
# the gateway is idempotent by request id, so the customer is never charged twice.
PAY_CLAIM_LEASE_SECONDS = 60


class IssueError(Exception):
    pass


@dataclass(frozen=True)
class Issued:
    request: PaymentRequest
    address: str
    payload: str


def address_for(base_url: str, payload: str, signature: bytes) -> str:
    return (
        f"{base_url.rstrip('/')}/pay/"
        f"{payload_mod.b64e(payload.encode())}.{payload_mod.b64e(signature)}"
    )


async def issue(
    session: AsyncSession, auth: KioskAuth, *, amount_minor: int, currency: str,
    description: str | None, settings: Settings,
) -> Issued:
    kiosk, location, organisation = auth.kiosk, auth.location, auth.organisation
    if kiosk.status != "active":
        raise IssueError("This kiosk is not active. Ask an administrator to enrol it again.")
    if location.status != "active":
        raise IssueError("This location is inactive.")
    if organisation.status == "closed":
        raise IssueError("This shop is closed.")
    if organisation.status != "active":
        raise IssueError("This organisation is suspended.")
    if not 1 <= amount_minor <= MAX_AMOUNT:
        raise IssueError("The amount must be between 0.01 and 999999.99.")
    if len(currency) != 3 or not currency.isalpha() or not currency.isupper():
        raise IssueError("The currency must be three capital letters.")
    description = (description or "").strip()[:80] or None

    signing_key = await session.get(SigningKey, organisation.signing_key_id)
    if signing_key is None:
        raise IssueError("This organisation has no signing key.")
    private_der = keys.decrypt(signing_key.private_key_enc, settings.kek)

    issued_at = int(time.time())
    expires_at = issued_at + settings.qr_ttl_seconds
    nonce = token(16)
    payload = payload_mod.build(
        org_id=organisation.id, kiosk_id=kiosk.id, amount_minor=amount_minor,
        currency=currency, iat=issued_at, exp=expires_at, nonce=nonce,
        key_id=signing_key.key_id,
    )
    signature = keys.sign(private_der, payload.encode())
    address = address_for(settings.app_base_url, payload, signature)
    if len(address.encode()) > MAX_ADDRESS_BYTES:  # NFR-02
        raise IssueError("The payment address is too long for this configuration.")

    request = PaymentRequest(
        id=new_id(), organisation_id=organisation.id, kiosk_id=kiosk.id, ref=ref(),
        description=description, amount_minor=amount_minor, currency=currency, nonce=nonce,
        signature=signature, key_id=signing_key.key_id,
        issued_at=datetime.fromtimestamp(issued_at, tz=timezone.utc),
        expires_at=datetime.fromtimestamp(expires_at, tz=timezone.utc),
        status="issued",
    )
    session.add(request)
    await session.commit()  # the row exists before the address is shown (10.1 step 9)
    return Issued(request=request, address=address, payload=payload)


@dataclass(frozen=True)
class Refusal:
    reason: str


@dataclass(frozen=True)
class Accepted:
    request_id: str
    session_token: str


def _same_phone(request: PaymentRequest, session_token: str | None) -> bool:
    """True when this browser already holds the session of this very code."""
    if not session_token or request.session_token_hash is None:
        return False
    return hmac.compare_digest(sha256(session_token), request.session_token_hash)


async def open_address(
    session: AsyncSession, *, payload_b64: str, signature_b64: str, source_ip: str | None,
    settings: Settings, session_token: str | None = None,
) -> Accepted | Refusal:
    # 1. decode the two segments
    try:
        raw = payload_mod.b64d(payload_b64)
    except (ValueError, TypeError):
        await events.log(session, type=events.BAD_SIGNATURE, source_ip=source_ip)
        await session.commit()
        return Refusal("bad-signature")
    try:
        signature = payload_mod.b64d(signature_b64)
    except (ValueError, TypeError):
        signature = b""
    if len(signature) != 64:
        await events.log(session, type=events.BAD_SIGNATURE, source_ip=source_ip)
        await session.commit()
        return Refusal("bad-signature")

    # 2. parse only to find which key to use, and only for that
    try:
        parsed = payload_mod.parse(raw)
    except payload_mod.PayloadError:
        await events.log(session, type=events.BAD_SIGNATURE, source_ip=source_ip)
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
                         source_ip=source_ip)
        await session.commit()
        return Refusal("bad-signature")

    # 3. the signature, over the exact bytes received
    if not keys.verify(signing_key.public_key, raw, signature):
        await events.log(session, type=events.BAD_SIGNATURE, organisation_id=parsed.org_id,
                         kiosk_id_claimed=parsed.kiosk_id, source_ip=source_ip)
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
                         kiosk_id_claimed=parsed.kiosk_id, source_ip=source_ip)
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
                         kiosk_id_verified=request.kiosk_id, source_ip=source_ip)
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
                         kiosk_id_verified=request.kiosk_id, source_ip=source_ip)
        await session.commit()
        if organisation is not None and organisation.status == "closed":
            return Refusal("closed")
        return Refusal("inactive")

    # 8. expiry
    if int(time.time()) > parsed.exp:
        await session.execute(
            update(PaymentRequest)
            .where(PaymentRequest.id == request.id, PaymentRequest.status == "issued")
            .values(status="expired")
            .execution_options(synchronize_session=False)
        )
        await events.log(session, type=events.EXPIRED, organisation_id=parsed.org_id,
                         kiosk_id_verified=request.kiosk_id, source_ip=source_ip)
        await session.commit()
        return Refusal("expired")

    # 8b. one phone, not two. The phone that scanned first keeps its session and may
    # reopen the page until it pays. Any other browser on the same code is refused,
    # and the attempt is recorded. Expiry is checked above, so it closes both.
    if request.status in ("scanned", "paying"):
        if _same_phone(request, session_token):
            return Accepted(request_id=request.id, session_token=session_token or "")
        await events.log(
            session, type=events.SECOND_DEVICE, organisation_id=parsed.org_id,
            kiosk_id_verified=request.kiosk_id, source_ip=source_ip,
        )
        await session.commit()
        return Refusal("used")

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
        await events.log(session, type=events.REPEATED, organisation_id=parsed.org_id,
                         kiosk_id_verified=request.kiosk_id, source_ip=source_ip)
        await session.commit()
        return Refusal("used")

    await session.commit()
    return Accepted(request_id=request.id, session_token=session_token)


async def session_request(session: AsyncSession, session_token: str | None) -> PaymentRequest | None:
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


@dataclass(frozen=True)
class PayOutcome:
    kind: str            # paid | declined | already
    request_id: str
    reference: str | None = None
    transaction_status: str | None = None


async def pay(session: AsyncSession, request: PaymentRequest) -> PayOutcome:
    """Claim, charge once, record. The claim comes before the gateway call."""
    lease = func.now() - timedelta(seconds=PAY_CLAIM_LEASE_SECONDS)
    won = (
        await session.execute(
            update(PaymentRequest)
            .where(
                PaymentRequest.id == request.id,
                or_(
                    PaymentRequest.status == "scanned",
                    and_(
                        PaymentRequest.status == "paying",
                        PaymentRequest.scanned_at.is_not(None),
                        PaymentRequest.scanned_at < lease,
                    ),
                ),
            )
            .values(status="paying")
            .returning(PaymentRequest.id)
            .execution_options(synchronize_session=False)
        )
    ).scalar_one_or_none()
    await session.commit()

    if won is None:
        current = (
            await session.execute(
                select(PaymentRequest.status, PaymentRequest.id).where(
                    PaymentRequest.id == request.id
                )
            )
        ).one_or_none()
        return PayOutcome(kind="already", request_id=request.id,
                          transaction_status=current[0] if current else None)

    try:
        charge = await gateway.charge(
            request_id=request.id, amount_minor=request.amount_minor, currency=request.currency,
            description=request.description,
        )
    except Exception:
        # Never leave the row in "paying": release the claim so a retry can run.
        await session.rollback()
        await session.execute(
            update(PaymentRequest)
            .where(PaymentRequest.id == request.id, PaymentRequest.status == "paying")
            .values(status="scanned")
            .execution_options(synchronize_session=False)
        )
        await session.commit()
        raise
    session.add(
        Transaction(
            id=new_id(), payment_request_id=request.id, reference=charge.reference,
            status="approved" if charge.approved else "declined", amount_minor=request.amount_minor,
        )
    )
    final = "paid" if charge.approved else "declined"
    await session.execute(
        update(PaymentRequest)
        .where(PaymentRequest.id == request.id, PaymentRequest.status == "paying")
        .values(status=final)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    return PayOutcome(kind=final, request_id=request.id, reference=charge.reference,
                      transaction_status="approved" if charge.approved else "declined")


async def transaction_of(session: AsyncSession, request_id: str) -> Transaction | None:
    return (
        await session.execute(
            select(Transaction).where(Transaction.payment_request_id == request_id)
        )
    ).scalar_one_or_none()
