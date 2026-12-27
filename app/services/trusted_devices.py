"""Trusted staff-check devices.

A short-lived (30 day) device cookie lets one shared counter tablet use
the standalone /staff-check page without typing a TOTP code for every
check. It is created only from a full password + TOTP session by an
owner or manager, and it is never a way around the two-factor rule:

- only the SHA-256 hash of the 256-bit token is stored;
- the cookie is HttpOnly, SameSite=Lax, Secure in production, and its
  path is /staff-check only, so a browser never sends it elsewhere;
- the middleware in main.py refuses any request that carries it to any
  other route (dashboard, settings, CSV export, invitations, /ops,
  mutations) and the standalone page accepts it only there;
- the enrolling user, their membership, role and location scope are
  read from the database on every request, so removing the user,
  deactivating the membership or taking away the role stops the device
  at once;
- revocation and expiry are checked on every request.
"""

import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException, Request
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from .. import access
from ..access import Ctx
from ..ids import new_id
from ..models import TrustedDevice, User
from ..settings import get_settings
from . import totp_auth

COOKIE = "sc_device"
COOKIE_PATH = "/staff-check"
LIFETIME = timedelta(days=30)
COOKIE_MAX_AGE = 30 * 24 * 3600
ENROLL_ROLES = ("owner", "manager")
LABEL_MAX = 80
DEFAULT_LABEL = "Staff check tablet"


class DeviceRefused(Exception):
    """The cookie names a device that may no longer be used here."""


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def hash_token(raw: str) -> bytes:
    """SHA-256 of the raw token. The only form ever stored."""
    return hashlib.sha256((raw or "").encode()).digest()


def new_token() -> str:
    """A fresh random 256-bit device token."""
    return secrets.token_urlsafe(32)


def is_active(device: TrustedDevice, now: datetime | None = None) -> bool:
    # True when the device is not revoked and not expired.
    now = now or datetime.now(timezone.utc)
    if device.revoked_at is not None:
        return False
    if _aware(device.expires_at) <= now:
        return False
    return True


async def enroll(
    session: AsyncSession, ctx: Ctx, label: str, *, current_token: str | None = None,
    now: datetime | None = None,
) -> tuple[TrustedDevice, str]:
    """Create a fresh device token. Caller commits.

    Rotates: any earlier active device of this organisation enrolled by
    this user under the same label, and the device presented in the
    current cookie, are revoked first, so one enrollment replaces one
    old token.
    """
    now = now or datetime.now(timezone.utc)
    label = " ".join((label or "").replace("\x00", "").split())[:LABEL_MAX]
    if not label:
        label = DEFAULT_LABEL
    old_ids = (
        await session.execute(
            select(TrustedDevice.id).where(
                TrustedDevice.organisation_id == ctx.org_id,
                TrustedDevice.created_by == ctx.user.id,
                TrustedDevice.label == label,
                TrustedDevice.revoked_at.is_(None),
            )
        )
    ).scalars().all()
    hashes: list[bytes] = []
    if current_token:
        hashes.append(hash_token(current_token))
    if old_ids:
        await session.execute(
            update(TrustedDevice)
            .where(TrustedDevice.id.in_(list(old_ids)))
            .values(revoked_at=now)
        )
    if hashes:
        await session.execute(
            update(TrustedDevice)
            .where(
                TrustedDevice.organisation_id == ctx.org_id,
                TrustedDevice.token_hash.in_(hashes),
                TrustedDevice.revoked_at.is_(None),
            )
            .values(revoked_at=now)
        )
    raw = new_token()
    location_ids = [] if ctx.is_owner else sorted(ctx.location_ids)
    device = TrustedDevice(
        id=new_id(), organisation_id=ctx.org_id, created_by=ctx.user.id,
        label=label, token_hash=hash_token(raw), location_ids=location_ids,
        created_at=now, expires_at=now + LIFETIME,
    )
    session.add(device)
    await session.flush()
    return device, raw


async def resolve(
    session: AsyncSession, request: Request, *, now: datetime | None = None,
) -> tuple[TrustedDevice, Ctx, User] | None:
    """The device and its live context, or None when no device cookie.

    Raises DeviceRefused when the cookie is present but the device is
    unknown, revoked or expired, or the enrolling user no longer has an
    active owner/manager membership in the organisation. The role and
    location scope are always read from the database again.
    """
    raw = request.cookies.get(COOKIE)
    if not raw:
        return None
    now = now or datetime.now(timezone.utc)
    device = (
        await session.execute(
            select(TrustedDevice).where(TrustedDevice.token_hash == hash_token(raw))
        )
    ).scalar_one_or_none()
    if device is None or not is_active(device, now):
        raise DeviceRefused()
    user = await session.get(User, device.created_by)
    if user is None or not totp_auth.session_allowed(user, get_settings()):
        raise DeviceRefused()
    try:
        ctx = await access.resolve(session, user, device.organisation_id)
    except HTTPException:
        raise DeviceRefused()
    if ctx.role not in ENROLL_ROLES:
        raise DeviceRefused()
    return device, ctx, user


async def revoke(
    session: AsyncSession, *, organisation_id: str, device_id: str,
    now: datetime | None = None,
) -> TrustedDevice | None:
    """Mark one device in this organisation revoked. Caller commits."""
    device = (
        await session.execute(
            select(TrustedDevice).where(
                TrustedDevice.id == device_id,
                TrustedDevice.organisation_id == organisation_id,
            )
        )
    ).scalar_one_or_none()
    if device is None:
        return None
    if device.revoked_at is None:
        device.revoked_at = now or datetime.now(timezone.utc)
    return device
