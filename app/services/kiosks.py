"""Kiosk enrolment, status changes and authentication (FR-17, FR-18, SEC-04)."""

from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import access
from ..access import Ctx
from ..ids import new_id
from ..models import Kiosk, Location, Organisation
from ..security import keys
from . import audit


class KioskError(Exception):
    pass


@dataclass(frozen=True)
class KioskAuth:
    kiosk: Kiosk
    location: Location
    organisation: Organisation


async def enrol(
    session: AsyncSession, ctx: Ctx, *, location_id: str, name: str,
) -> tuple[Kiosk, str]:
    # The column holds 120 characters. Refuse a long name here so a forged form
    # post is a form error and never a database error.
    name = name.strip()
    if not 1 <= len(name) <= 120:
        raise KioskError("The kiosk name must be 1 to 120 characters.")
    location = await access.get_location(session, ctx, location_id)

    # (location_id, name) is unique in the table; answer with a form error.
    clash = (
        await session.execute(
            select(func.count()).select_from(Kiosk).where(
                Kiosk.location_id == location.id, Kiosk.name == name
            )
        )
    ).scalar_one()
    if clash:
        raise KioskError("A kiosk with this name already exists at this location.")

    active = (
        await session.execute(
            select(func.count()).select_from(Kiosk).where(
                Kiosk.organisation_id == ctx.org_id, Kiosk.status == "active"
            )
        )
    ).scalar_one()
    if active >= ctx.organisation.tier_limit:
        raise KioskError(
            f"This organisation has reached its limit of {ctx.organisation.tier_limit} active kiosks."
        )

    secret = keys.new_kiosk_secret()
    kiosk = Kiosk(
        id=new_id(), location_id=location.id, organisation_id=ctx.org_id, name=name,
        secret_hash=keys.kiosk_secret_hash(secret), status="active",
    )
    session.add(kiosk)
    await audit.write(session, organisation_id=ctx.org_id, actor_user_id=ctx.user.id,
                      action="kiosk.enrolled", target=f"{location.name} / {kiosk.name}")
    await session.commit()
    return kiosk, secret


async def rotate_secret(session: AsyncSession, ctx: Ctx, kiosk_id: str) -> tuple[Kiosk, str]:
    """Replace the secret of one kiosk. The old secret stops matching at once.

    The kiosk id, its name, its location and its history stay the same; only the
    hash in the row changes, so nothing has to be enrolled again.
    """
    kiosk = await access.get_kiosk(session, ctx, kiosk_id)
    if kiosk.status == "revoked":
        raise KioskError("A revoked kiosk cannot be changed.")
    secret = keys.new_kiosk_secret()
    kiosk.secret_hash = keys.kiosk_secret_hash(secret)
    await audit.write(session, organisation_id=ctx.org_id, actor_user_id=ctx.user.id,
                      action="kiosk.secret_rotated", target=kiosk.name)
    await session.commit()
    return kiosk, secret


async def set_status(session: AsyncSession, ctx: Ctx, kiosk_id: str, status: str) -> Kiosk:
    if status not in {"disabled", "revoked"}:
        raise KioskError("Unknown kiosk status.")
    kiosk = await access.get_kiosk(session, ctx, kiosk_id)
    if kiosk.status == "revoked":
        raise KioskError("A revoked kiosk cannot be changed.")
    kiosk.status = status
    if status == "revoked":
        kiosk.revoked_at = datetime.now(timezone.utc)
    await audit.write(session, organisation_id=ctx.org_id, actor_user_id=ctx.user.id,
                      action=f"kiosk.{status}", target=kiosk.name)
    await session.commit()
    return kiosk


def parse_header(value: str | None) -> tuple[str, str] | None:
    if not value or not value.startswith("Kiosk "):
        return None
    rest = value[len("Kiosk "):].strip()
    if ":" not in rest:
        return None
    kiosk_id, secret = rest.split(":", 1)
    if not kiosk_id or not secret:
        return None
    return kiosk_id, secret


async def authenticate(session: AsyncSession, header: str | None) -> KioskAuth | None:
    """Kiosk credentials, never a cookie. Same answer for unknown id and bad secret."""
    parsed = parse_header(header)
    if parsed is None:
        return None
    kiosk_id, secret = parsed

    kiosk = (await session.execute(select(Kiosk).where(Kiosk.id == kiosk_id))).scalar_one_or_none()
    matched = keys.kiosk_secret_matches(secret, kiosk.secret_hash if kiosk else None)
    if kiosk is None or not matched:
        return None

    location = await session.get(Location, kiosk.location_id)
    organisation = await session.get(Organisation, kiosk.organisation_id)
    if location is None or organisation is None:
        return None

    kiosk.last_seen_at = datetime.now(timezone.utc)
    return KioskAuth(kiosk=kiosk, location=location, organisation=organisation)
