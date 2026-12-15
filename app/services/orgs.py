"""Organisation registration, invitations and memberships (FR-14, FR-16, SEC-07)."""

from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..access import Ctx, not_found
from ..ids import new_id, sha256, token
from ..models import (
    Invitation, InvitationLocation, Location, Membership, MembershipLocation, Organisation,
    SigningKey, User,
)
from ..security import keys, passwords
from ..settings import Settings
from . import audit

ROLES = {"owner", "manager", "viewer"}


class RegistrationError(Exception):
    pass


class InviteError(Exception):
    pass


class ShopError(Exception):
    pass


MAX_EMAIL = 254


def normalise_email(email: str) -> str:
    return email.strip().lower()


def valid_email(email: str) -> bool:
    """The column holds 254 characters. One @, a local part and a dotted domain."""
    email = email.strip()
    if not 3 <= len(email) <= MAX_EMAIL or email.count("@") != 1 or " " in email:
        return False
    local, _, domain = email.partition("@")
    return bool(local) and "." in domain and not domain.startswith(".")


async def close_shop(session: AsyncSession, ctx: Ctx, *, confirm: str) -> None:
    """Close the shop. No row is deleted; the status of the organisation changes."""
    if confirm.strip() != ctx.organisation.name:
        raise ShopError("Type the shop name exactly to close the shop.")
    ctx.organisation.status = "closed"
    await audit.write(session, organisation_id=ctx.org_id, actor_user_id=ctx.user.id,
                      action="org.closed", target=ctx.organisation.name)
    await audit.write_platform(session, actor_user_id=ctx.user.id,
                               action="ops.shop_closed", target=ctx.organisation.name)
    await session.commit()


async def reopen_shop(session: AsyncSession, ctx: Ctx) -> None:
    ctx.organisation.status = "active"
    await audit.write(session, organisation_id=ctx.org_id, actor_user_id=ctx.user.id,
                      action="org.reopened", target=ctx.organisation.name)
    await audit.write_platform(session, actor_user_id=ctx.user.id,
                               action="ops.shop_reopened", target=ctx.organisation.name)
    await session.commit()


async def user_by_email(session: AsyncSession, email: str) -> User | None:
    return (
        await session.execute(select(User).where(func.lower(User.email) == normalise_email(email)))
    ).scalar_one_or_none()


async def register(
    session: AsyncSession, *, org_name: str, email: str, password: str, location_name: str,
    settings: Settings,
) -> tuple[User, Organisation]:
    """User, organisation, signing key, owner membership and first location, at once.

    No operator is involved: this is the whole of NFR-04.
    """
    if not valid_email(email):
        raise RegistrationError("Enter a valid email address.")
    email = normalise_email(email)
    if await user_by_email(session, email) is not None:
        raise RegistrationError("An account with this email already exists. Sign in instead.")
    # The column holds 120 characters and the table rejects anything shorter than
    # two. Check here so a long name is a form error, not a database error.
    org_name = org_name.strip()
    if not 2 <= len(org_name) <= 120:
        raise RegistrationError("The organisation name must be 2 to 120 characters.")
    location_name = location_name.strip()
    if not 1 <= len(location_name) <= 120:
        raise RegistrationError("The first location must be 1 to 120 characters.")
    problem = passwords.check_strength(password)
    if problem:
        raise RegistrationError(problem)

    org = Organisation(id=new_id(), name=org_name, status="active")
    session.add(org)
    await session.flush()

    key_id, public_der, private_der = keys.generate(org_name)
    session.add(
        SigningKey(
            key_id=key_id, organisation_id=org.id, public_key=public_der,
            private_key_enc=keys.encrypt(private_der, settings.kek),
        )
    )
    await session.flush()
    org.signing_key_id = key_id

    user = User(id=new_id(), email=email,
                password_hash=await passwords.hash_password_async(password))
    session.add(user)
    await session.flush()

    session.add(Membership(id=new_id(), organisation_id=org.id, user_id=user.id, role="owner"))
    location = Location(id=new_id(), organisation_id=org.id, name=location_name)
    session.add(location)
    await session.flush()

    await audit.write(session, organisation_id=org.id, actor_user_id=user.id,
                      action="org.created", target=org.name)
    await audit.write(session, organisation_id=org.id, actor_user_id=user.id,
                      action="signing_key.created", target=key_id)
    await session.commit()
    return user, org


# ------------------------------------------------------------------ invitations
async def invite(
    session: AsyncSession, ctx: Ctx, *, email: str, role: str, location_ids: list[str],
    settings: Settings,
) -> tuple[Invitation, str]:
    role = role.strip().lower()
    if not valid_email(email):
        raise InviteError("Enter a valid email address.")
    if role not in ROLES:
        raise InviteError("Choose a role.")
    if role in {"manager", "viewer"} and not location_ids:
        raise InviteError("Choose at least one location for a manager or a viewer.")
    if role == "owner":
        location_ids = []
    # The same location sent twice is one link, not a primary-key clash.
    location_ids = list(dict.fromkeys(location_ids))

    # a location id from another organisation must not be attached
    if location_ids:
        owned = set(
            (
                await session.execute(
                    select(Location.id).where(
                        Location.organisation_id == ctx.org_id, Location.id.in_(location_ids)
                    )
                )
            ).scalars()
        )
        if owned != set(location_ids):
            raise InviteError("Choose locations from this organisation.")

    raw = token(32)
    invitation = Invitation(
        id=new_id(), organisation_id=ctx.org_id, email=normalise_email(email), role=role,
        token_hash=sha256(raw), invited_by=ctx.user.id,
        expires_at=datetime.now(timezone.utc) + timedelta(hours=settings.invite_ttl_hours),
    )
    session.add(invitation)
    await session.flush()
    for location_id in location_ids:
        session.add(InvitationLocation(invitation_id=invitation.id, location_id=location_id))

    await audit.write(session, organisation_id=ctx.org_id, actor_user_id=ctx.user.id,
                      action="member.invited", target=normalise_email(email))
    await session.commit()
    return invitation, raw


async def invitation_by_token(session: AsyncSession, raw: str) -> Invitation | None:
    return (
        await session.execute(select(Invitation).where(Invitation.token_hash == sha256(raw)))
    ).scalar_one_or_none()


def invitation_open(invitation: Invitation | None, now: datetime | None = None) -> bool:
    now = now or datetime.now(timezone.utc)
    return invitation is not None and invitation.used_at is None and invitation.expires_at > now


async def invitation_locations(session: AsyncSession, invitation_id: str) -> list[str]:
    return list(
        (
            await session.execute(
                select(InvitationLocation.location_id).where(
                    InvitationLocation.invitation_id == invitation_id
                )
            )
        ).scalars()
    )


async def accept_invite(
    session: AsyncSession, *, invitation: Invitation, user: User,
) -> Membership:
    """Attach an existing account to the inviting organisation. Token is single use."""
    if invitation.used_at is not None:
        raise InviteError("This invitation has already been used.")

    existing = (
        await session.execute(
            select(Membership).where(
                Membership.organisation_id == invitation.organisation_id,
                Membership.user_id == user.id,
            )
        )
    ).scalar_one_or_none()

    if existing is not None and existing.deactivated_at is None:
        raise InviteError("You already belong to this organisation.")

    if existing is not None:
        existing.deactivated_at = None
        existing.role = invitation.role
        membership = existing
    else:
        membership = Membership(
            id=new_id(), organisation_id=invitation.organisation_id, user_id=user.id,
            role=invitation.role,
        )
        session.add(membership)
        await session.flush()

    # A member who was deactivated keeps the old links. Replace them, so the new
    # invitation cannot collide with the primary key of an existing row.
    await session.execute(
        delete(MembershipLocation).where(MembershipLocation.membership_id == membership.id)
    )
    for location_id in await invitation_locations(session, invitation.id):
        session.add(MembershipLocation(membership_id=membership.id, location_id=location_id))

    invitation.used_at = datetime.now(timezone.utc)
    await session.flush()
    await audit.write(session, organisation_id=invitation.organisation_id, actor_user_id=user.id,
                      action="member.invited", target=user.email)
    await session.commit()
    return membership


async def memberships_of(session: AsyncSession, user_id: str) -> list[Membership]:
    return list(
        (
            await session.execute(
                select(Membership).where(
                    Membership.user_id == user_id, Membership.deactivated_at.is_(None)
                )
            )
        ).scalars()
    )


async def _scoped_membership(session: AsyncSession, ctx: Ctx, membership_id: str) -> Membership:
    row = (
        await session.execute(
            select(Membership).where(
                Membership.id == membership_id, Membership.organisation_id == ctx.org_id
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise not_found()
    return row


async def _owner_count(session: AsyncSession, organisation_id: str) -> int:
    return (
        await session.execute(
            select(func.count()).select_from(Membership).where(
                Membership.organisation_id == organisation_id,
                Membership.role == "owner",
                Membership.deactivated_at.is_(None),
            )
        )
    ).scalar_one()


async def change_role(session: AsyncSession, ctx: Ctx, membership_id: str, role: str) -> None:
    if role not in ROLES:
        raise InviteError("Choose a role.")
    membership = await _scoped_membership(session, ctx, membership_id)
    if membership.user_id == ctx.user.id:
        raise InviteError("You cannot change your own role.")
    if membership.role == "owner" and role != "owner":
        if await _owner_count(session, ctx.org_id) <= 1:
            raise InviteError("An organisation needs at least one owner.")
    membership.role = role
    await audit.write(session, organisation_id=ctx.org_id, actor_user_id=ctx.user.id,
                      action="member.role_changed", target=membership.user_id)
    await session.commit()


async def deactivate_member(session: AsyncSession, ctx: Ctx, membership_id: str) -> None:
    membership = await _scoped_membership(session, ctx, membership_id)
    if membership.user_id == ctx.user.id:
        raise InviteError("You cannot deactivate yourself.")
    if membership.role == "owner" and await _owner_count(session, ctx.org_id) <= 1:
        raise InviteError("An organisation needs at least one owner.")
    membership.deactivated_at = datetime.now(timezone.utc)
    await audit.write(session, organisation_id=ctx.org_id, actor_user_id=ctx.user.id,
                      action="member.deactivated", target=membership.user_id)
    await session.commit()
