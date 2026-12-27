"""The landing-page demo (FR-01 to FR-07, shown without a sign-in).

The demo uses a real organisation, a real kiosk and the real signing service.
It is not a mock: the code on the landing page carries a genuine ECDSA P-256
signature from the demo organisation's key.

The scenario accounts carry the seeded-demo exemption from mandatory
TOTP (users.totp_demo_exempt), set here at creation time only; they
have random passwords and are never signed in to. Real organisation
accounts are not exempt, and neither is a demo-looking email address
registered through the normal form.

A fresh code would accept its first scan, so the demo consumes one scan before
it shows the code. That makes the "Try to reuse it" button honest: the first
use already happened, and the second is refused by the same conditional update
that protects every other code.
"""

from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from ..ids import token
from ..models import Kiosk, Location, Organisation, PaymentRequest
from ..security import payload as payload_mod
from ..settings import Settings
from . import payments
from .kiosks import KioskAuth


@dataclass(frozen=True)
class ScenarioSpec:
    key: str
    org_name: str
    email: str
    location_name: str
    kiosk_name: str
    amount_minor: int
    description: str


SCENARIOS: dict[str, ScenarioSpec] = {
    "ev": ScenarioSpec(
        key="ev",
        org_name="VoltGrid Charging",
        email="demo-ev@signum.local",
        location_name="Fast Charger · Bay 04",
        kiosk_name="Charger EV-04",
        amount_minor=680,
        description="EV fast charge · 20 kWh",
    ),
    "transit": ScenarioSpec(
        key="transit",
        org_name="MetroLink Transit",
        email="demo-transit@signum.local",
        location_name="Central Station · Gate B",
        kiosk_name="Ticket Kiosk T-02",
        amount_minor=320,
        description="Airport express single",
    ),
    "vending": ScenarioSpec(
        key="vending",
        org_name="FreshDrop Vending",
        email="demo-vending@signum.local",
        location_name="Tech Campus · Hall A",
        kiosk_name="Vending VM-11",
        amount_minor=240,
        description="Cold brew & snack",
    ),
    "retail": ScenarioSpec(
        key="retail",
        org_name="Nordic Roasters",
        email="demo-retail@signum.local",
        location_name="Flagship · Counter 1",
        kiosk_name="Self-Checkout POS-01",
        amount_minor=590,
        description="Filter coffee & pastry",
    ),
}
DEFAULT_SCENARIO = "ev"


class DemoError(Exception):
    pass


def _resolve_scenario(scenario: str | None) -> ScenarioSpec:
    # Pick the named scenario, or the default one.
    if scenario and scenario in SCENARIOS:
        return SCENARIOS[scenario]
    return SCENARIOS[DEFAULT_SCENARIO]


async def _tenant(session: AsyncSession, settings: Settings, spec: ScenarioSpec) -> KioskAuth:
    """Find or create the scenario demo tenant once with an advisory lock."""
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(CAST(:lock_key AS text)))"),
        {"lock_key": f"signum-demo-{spec.key}"},
    )

    organisation = (
        await session.execute(select(Organisation).where(Organisation.name == spec.org_name, Organisation.is_demo.is_(True)))
    ).scalars().first()

    if organisation is None:
        from .. import access
        from . import kiosks, orgs

        user, organisation = await orgs.register(
            session,
            org_name=spec.org_name,
            email=spec.email,
            password=token(24),
            location_name=spec.location_name,
            settings=settings, allow_reserved_demo=True,
        )
        user.totp_demo_exempt = True  # seeded demo exemption, creation time only
        organisation.is_demo = True
        user.is_demo = True
        await session.commit()
        location = (
            await session.execute(
                select(Location).where(Location.organisation_id == organisation.id)
            )
        ).scalars().first()
        ctx = await access.resolve(session, user, organisation.id)
        kiosk, _secret = await kiosks.enrol(
            session, ctx, location_id=location.id, name=spec.kiosk_name
        )
    else:
        kiosk = (
            await session.execute(
                select(Kiosk).where(
                    Kiosk.organisation_id == organisation.id, Kiosk.status == "active"
                ).order_by(Kiosk.created_at)
            )
        ).scalars().first()
        if kiosk is None:
            raise DemoError("The demo kiosk is not available.")
        location = await session.get(Location, kiosk.location_id)

    if location is None:
        raise DemoError("The demo location is missing.")
    return KioskAuth(kiosk=kiosk, location=location, organisation=organisation)


@dataclass(frozen=True)
class DemoCode:
    scenario: str
    request_id: str
    organisation: str
    location: str
    kiosk: str
    amount_minor: int
    currency: str
    description: str | None
    address: str
    ref: str
    issued_at: int
    expires_at: int
    nonce: str
    key_id: str


async def issue(
    session: AsyncSession, settings: Settings, scenario: str | None = None
) -> DemoCode:
    # Issue a real signed demo code and consume its first scan.
    spec = _resolve_scenario(scenario)
    auth = await _tenant(session, settings, spec)
    issued = await payments.issue(
        session,
        auth,
        amount_minor=spec.amount_minor,
        currency="EUR",
        description=spec.description,
        settings=settings,
    )

    # The demo has already been used once. This is the same consume path as a
    # customer scan, so the button that follows tests the real rule.
    token_part = issued.address.split("/pay/", 1)[-1]
    payload_b64, signature_b64 = token_part.rsplit(".", 1)
    await payments.open_address(
        session,
        payload_b64=payload_b64,
        signature_b64=signature_b64,
        source_address=None,  # server-side demo scan: no source reference
        settings=settings,
    )

    request = issued.request
    return DemoCode(
        scenario=spec.key,
        request_id=request.id,
        organisation=auth.organisation.name,
        location=auth.location.name,
        kiosk=auth.kiosk.name,
        amount_minor=request.amount_minor,
        currency=request.currency,
        description=request.description,
        address=issued.address,
        ref=request.ref,
        issued_at=int(request.issued_at.timestamp()),
        expires_at=int(request.expires_at.timestamp()),
        nonce=request.nonce,
        key_id=request.key_id,
    )


async def reuse(session: AsyncSession, settings: Settings, address: str) -> str:
    """Run a second scan of a demo code and return the refusal reason."""
    if not isinstance(address, str) or "/pay/" not in address:
        raise DemoError("This is not a payment address.")
    token_part = address.split("/pay/", 1)[-1].split("?", 1)[0].split("#", 1)[0]
    if "." not in token_part:
        raise DemoError("This is not a payment address.")
    payload_b64, signature_b64 = token_part.rsplit(".", 1)

    try:
        parsed = payload_mod.parse(payload_mod.b64d(payload_b64))
    except (ValueError, TypeError) as exc:
        raise DemoError("This is not a payment address.") from exc

    demo_org_names = [spec.org_name for spec in SCENARIOS.values()]  # names reserved; flag is authority
    demo_ids = {
        row.id
        for row in (
            await session.execute(select(Organisation).where(Organisation.name.in_(demo_org_names), Organisation.is_demo.is_(True), Organisation.is_demo.is_(True)))
        ).scalars()
    }
    if parsed.org_id not in demo_ids:
        raise DemoError("Only a demo code can be tried here.")

    outcome = await payments.open_address(
        session,
        payload_b64=payload_b64,
        signature_b64=signature_b64,
        source_address=None,  # server-side demo scan: no source reference
        settings=settings,
    )
    if isinstance(outcome, payments.Accepted):
        return "accepted"
    return outcome.reason


@dataclass(frozen=True)
class DemoQr:
    """A demo QR image lookup: ok, gone (expired/finished) or missing."""

    state: str  # "ok" | "gone" | "missing"
    address: str | None = None
    expires_at: int | None = None
    status: str | None = None


async def qr_code(session: AsyncSession, request_id: str) -> DemoQr:
    """Only a live demo tenant request yields a QR address.

    The route is public, so a request id from any other organisation
    must not yield that organisation's address (missing), and a demo
    code that has expired or reached a final status is gone: its QR
    image is not served again after the 90-second life ends.
    """
    demo_org_names = [spec.org_name for spec in SCENARIOS.values()]  # names reserved; flag is authority
    row = (
        await session.execute(
            select(PaymentRequest)
            .join(Organisation, Organisation.id == PaymentRequest.organisation_id)
            .where(
                PaymentRequest.id == request_id,
                Organisation.name.in_(demo_org_names), Organisation.is_demo.is_(True),
            )
        )
    ).scalar_one_or_none()
    if row is None or row.signature is None:
        return DemoQr(state="missing")
    expires_at = row.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if row.status not in {"issued", "scanned"} or expires_at <= datetime.now(timezone.utc):
        return DemoQr(
            state="gone", expires_at=int(expires_at.timestamp()), status=row.status
        )
    from ..settings import get_settings

    payload = payload_mod.build(
        org_id=row.organisation_id,
        kiosk_id=row.kiosk_id,
        amount_minor=row.amount_minor,
        currency=row.currency,
        iat=int(row.issued_at.timestamp()),
        exp=int(row.expires_at.timestamp()),
        nonce=row.nonce,
        key_id=row.key_id,
    )
    return DemoQr(
        state="ok",
        address=payments.address_for(get_settings().app_base_url, payload, row.signature),
        expires_at=int(expires_at.timestamp()),
        status=row.status,
    )


async def qr_address(session: AsyncSession, request_id: str) -> str | None:
    # The QR address of a live demo code, or None.
    result = await qr_code(session, request_id)
    return result.address if result.state == "ok" else None
