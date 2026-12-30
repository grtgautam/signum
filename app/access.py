"""The only module that knows how to scope a query (section 8).

Every dashboard route resolves its organisation and location scope here. No
route builds its own filter, and a record that belongs to another organisation
is answered exactly like a record that does not exist.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import Select, false, select
from sqlalchemy.ext.asyncio import AsyncSession

from .models import Kiosk, Location, Membership, MembershipLocation, Organisation, PaymentRequest, User


@dataclass(frozen=True)
class Ctx:
    user: User
    organisation: Organisation
    membership: Membership
    role: str                      # owner | manager | viewer
    location_ids: frozenset[str]   # empty for an owner: the owner sees everything
    is_owner: bool

    @property
    def org_id(self) -> str:
        # Shortcut for the organisation id.
        return self.organisation.id


class ShopClosed(Exception):
    """The owner closed the shop. Every console page answers with one page."""

    def __init__(self, organisation: Organisation, role: str) -> None:
        self.organisation = organisation
        self.role = role


def not_found() -> HTTPException:
    """One answer for foreign and for missing. The message is never varied."""
    return HTTPException(status_code=404)


async def resolve(
    session: AsyncSession, user: User, organisation_id: str | None, *,
    allow_closed: bool = False,
) -> Ctx:
    # Load the user's organisation, membership, role and location scope.
    if not organisation_id:
        raise not_found()

    organisation = await session.get(Organisation, organisation_id)
    if organisation is None:
        raise not_found()

    membership = (
        await session.execute(
            select(Membership).where(
                Membership.user_id == user.id,
                Membership.organisation_id == organisation_id,
                Membership.deactivated_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if membership is None:
        raise not_found()

    # Separation of exemptions: a demo account, the operator, or a
    # not-yet-enrolled demo-exempt account may never enter a real
    # organisation password-only. They need a separate real account
    # with mandatory TOTP. Demo organisations stay open to demo users.
    if not organisation.is_demo and (
        user.is_demo or user.is_operator or user.totp_exempt
    ):
        raise HTTPException(
            status_code=403,
            detail="Demo and operator accounts cannot enter a real organisation.",
        )

    # The owner closed the shop. The membership is read first, so the closed page
    # can offer the owner the way back and clear the cookie of everyone else.
    if organisation.status == "closed" and not allow_closed:
        raise ShopClosed(organisation, membership.role)

    location_ids: frozenset[str] = frozenset()
    if membership.role != "owner":
        rows = (
            await session.execute(
                select(MembershipLocation.location_id).where(
                    MembershipLocation.membership_id == membership.id
                )
            )
        ).scalars()
        location_ids = frozenset(rows)

    return Ctx(
        user=user,
        organisation=organisation,
        membership=membership,
        role=membership.role,
        location_ids=location_ids,
        is_owner=membership.role == "owner",
    )


def scoped(ctx: Ctx, stmt: Select, column) -> Select:
    """Add the organisation filter. column is the organisation_id column of the model."""
    return stmt.where(column == ctx.org_id)


def location_filter(ctx: Ctx, stmt: Select, column) -> Select:
    """Owners see every location. Everyone else sees the assigned ones, and none
    when nothing is assigned (an empty IN list is false, not 'all')."""
    if ctx.is_owner:
        return stmt
    if not ctx.location_ids:
        return stmt.where(false())
    return stmt.where(column.in_(sorted(ctx.location_ids)))


async def get_location(session: AsyncSession, ctx: Ctx, location_id: str) -> Location:
    # Load one location inside the caller's scope, or answer 404.
    stmt = location_filter(ctx, scoped(ctx, select(Location), Location.organisation_id), Location.id)
    row = (await session.execute(stmt.where(Location.id == location_id))).scalar_one_or_none()
    if row is None:
        raise not_found()
    return row


async def get_kiosk(session: AsyncSession, ctx: Ctx, kiosk_id: str) -> Kiosk:
    # Load one kiosk inside the caller's scope, or answer 404.
    stmt = location_filter(
        ctx, scoped(ctx, select(Kiosk), Kiosk.organisation_id), Kiosk.location_id
    )
    row = (await session.execute(stmt.where(Kiosk.id == kiosk_id))).scalar_one_or_none()
    if row is None:
        raise not_found()
    return row


async def get_request(session: AsyncSession, ctx: Ctx, request_id: str) -> PaymentRequest:
    # Load one payment request inside the caller's scope, or answer 404.
    stmt = (
        scoped(ctx, select(PaymentRequest), PaymentRequest.organisation_id)
        .join(Kiosk, Kiosk.id == PaymentRequest.kiosk_id)
    )
    stmt = location_filter(ctx, stmt, Kiosk.location_id)
    row = (await session.execute(stmt.where(PaymentRequest.id == request_id))).scalar_one_or_none()
    if row is None:
        raise not_found()
    return row


def require(ctx: Ctx, *roles: str) -> None:
    """403 on a missing right. It never reveals a record the caller cannot see."""
    if ctx.role not in roles:
        raise HTTPException(status_code=403)


VILNIUS = ZoneInfo("Europe/Vilnius")


def today_start() -> datetime:
    """Midnight in Europe/Vilnius, expressed in UTC.

    The pages show every time in Vilnius time, so the console must count
    the same day. A UTC midnight would put the boundary at 02:00 Vilnius
    time and leave the first hours of the day out of the total.
    """
    local = datetime.now(VILNIUS)
    return local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)


def is_demo_ctx(ctx: Ctx) -> bool:
    # True when the organisation or the user is a demo one.
    return bool(ctx.organisation.is_demo or ctx.user.is_demo)


def require_not_demo(ctx: Ctx) -> None:
    """Demo sandbox: public demo accounts cannot do destructive/export actions."""
    if is_demo_ctx(ctx):
        raise HTTPException(status_code=403, detail="Demo account: this action is disabled in the demo sandbox.")


# Demo default-deny: every dashboard POST is refused for a demo
# context except these read-only searches. Adding a dashboard
# mutation therefore cannot accidentally become demo-writable;
# it must be added here deliberately, with a reason.
DEMO_POST_ALLOWLIST = frozenset({"/app/transactions", "/app/check", "/staff-check"})


def require_demo_mutation_allowed(ctx: Ctx, method: str, path: str) -> None:
    # Demo sandbox: refuse dashboard POSTs that are not in the allowlist.
    if method.upper() != "POST" or not is_demo_ctx(ctx):
        return
    if path.rstrip("/") in DEMO_POST_ALLOWLIST:
        return
    # Enrolling a kiosk is allowed in the demo sandbox so the full
    # kiosk -> connect -> code -> phone pay flow can be tested without
    # touching destructive settings, billing, secret rotation or staff.
    if path.startswith("/app/locations/") and path.rstrip("/").endswith("/kiosks/new"):
        return
    raise HTTPException(
        status_code=403,
        detail="Demo account: this action is disabled in the demo sandbox.",
    )
