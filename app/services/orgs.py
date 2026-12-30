"""Organisation registration, invitations and memberships (FR-14, FR-16, SEC-07)."""

from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..access import Ctx, not_found
from ..ids import new_id, sha256, token
from ..models import (
    Invitation, InvitationLocation, Kiosk, Location, Membership, MembershipLocation,
    Organisation, SigningKey, User,
)
from ..security import keys, passwords
from ..settings import Settings
from . import audit

ROLES = {"owner", "manager", "viewer"}
RESERVED_DEMO_NAMES = {"voltgrid charging", "metrolink transit", "freshdrop vending", "nordic roasters"}


def is_reserved_demo_name(name: str) -> bool:
    """Reserved landing-demo names, however spaced or capitalised."""
    normalised = " ".join((name or "").strip().lower().split())
    return normalised in RESERVED_DEMO_NAMES


def is_exempt_account(user: User) -> bool:
    """Demo / operator / demo-exempt: never a real-organisation member."""
    return bool(user.is_demo or user.is_operator or user.totp_exempt)


class RegistrationError(Exception):
    pass


class InviteError(Exception):
    pass


class ShopError(Exception):
    pass


MAX_EMAIL = 254

# Registration wizard templates by business type. The type itself is
# not stored: it only pre-fills the first kiosk's context, screen
# scene and amount presets, which the owner can edit or skip. There
# is no brand-colour field in the schema, so the wizard does not ask
# for one; the logo uses the existing organisation logo columns.
NEUTRAL_PRESET_NOTE = (
    "How long the payment covers is optional. Leave it empty unless the price is for a set time."
)

# Every piece of type-specific wording the registration wizard shows lives
# here: the kiosk defaults, the only customer-entry options that belong to
# the type, the preset hint, the scene and the presets. A cafe never shows
# parking wording; a library shows a print job code; a shop or other type
# shows neutral text.
BUSINESS_TEMPLATES = {
    "parking": {
        "label": "Parking", "kiosk_name": "Parking kiosk 1",
        "location_placeholder": "Parking, Kaunas",
        "context_type": "parking_plate", "context_label": "Vehicle plate",
        "context_options": (("parking_plate", "Vehicle plate"),),
        "preset_note": "How long the payment covers is optional. Use it for timed parking prices (30, 60, 120 minutes).",
        "scene": "parking",
        "presets": [("Parking 30 minutes", "2.50", "30"),
                    ("Parking 1 hour", "5.00", "60"),
                    ("Parking 2 hours", "7.00", "120")],
        "max_amount": "20.00",
    },
    "cafe": {
        "label": "Cafe", "kiosk_name": "Cafe kiosk 1",
        "location_placeholder": "Cafe, Kaunas",
        "context_type": "order_number", "context_label": "Order number",
        "context_options": (("order_number", "Order number"),),
        "preset_note": "How long the payment covers is optional. Leave it empty for cafe prices.",
        "scene": "cafe",
        "presets": [("Espresso", "2.50", ""), ("Coffee and cake", "4.50", ""),
                    ("Lunch menu", "8.90", "")],
        "max_amount": "20.00",
    },
    "library": {
        "label": "Library", "kiosk_name": "Library kiosk 1",
        "location_placeholder": "Library, Vilnius",
        "context_type": "custom", "context_label": "Print job code",
        "context_options": (("custom", "Job code"),),
        "preset_note": "How long the payment covers is optional. Leave it empty for printing jobs.",
        "scene": "library",
        "presets": [("Printing", "3.00", ""), ("Printing and binding", "6.00", ""),
                    ("", "", "")],
        "max_amount": "20.00",
    },
    "shop": {
        "label": "Shop", "kiosk_name": "Shop kiosk 1",
        "location_placeholder": "Shop, Klaipeda",
        "context_type": "none", "context_label": "",
        "context_options": (("none", "Nothing extra"), ("custom", "Custom label")),
        "preset_note": NEUTRAL_PRESET_NOTE,
        "scene": "",
        "presets": [("Item", "5.00", ""), ("", "", ""), ("", "", "")],
        "max_amount": "",
    },
    "other": {
        "label": "Other", "kiosk_name": "Kiosk 1",
        "location_placeholder": "Main location",
        "context_type": "none", "context_label": "",
        "context_options": (("none", "Nothing extra"), ("custom", "Custom label")),
        "preset_note": NEUTRAL_PRESET_NOTE,
        "scene": "",
        "presets": [("", "", ""), ("", "", ""), ("", "", "")],
        "max_amount": "",
    },
}


def normalise_email(email: str) -> str:
    # One stored form per address: trimmed and lower case.
    return email.strip().lower()


def valid_email(email: str) -> bool:
    """The column holds 254 characters. One @, a local part and a dotted domain."""
    email = email.strip()
    if not 3 <= len(email) <= MAX_EMAIL or email.count("@") != 1 or " " in email:
        return False
    local, _, domain = email.partition("@")
    return bool(local) and "." in domain and not domain.startswith(".")


async def close_shop(session: AsyncSession, ctx: Ctx, *, confirm: str) -> None:
    """Close the shop. No row is deleted; the status of the organisation changes.

    Only active -> closed. A suspended shop cannot be closed by its
    owner and then reopened, which would undo the operator suspension.
    """
    if ctx.organisation.is_demo or ctx.user.is_demo:
        raise ShopError("Demo account: closing is disabled in the demo sandbox.")
    if confirm.strip() != ctx.organisation.name:
        raise ShopError("Type the organisation name exactly to close the organisation.")
    result = await session.execute(
        update(Organisation)
        .where(Organisation.id == ctx.org_id, Organisation.status == "active")
        .values(status="closed")
    )
    if result.rowcount != 1:
        await session.commit()  # no-op update; keeps loaded objects usable
        raise ShopError("Only an active organisation can be closed.")
    ctx.organisation.status = "closed"
    await audit.write(session, organisation_id=ctx.org_id, actor_user_id=ctx.user.id,
                      action="org.closed", target=ctx.organisation.name)
    await audit.write_platform(session, actor_user_id=ctx.user.id,
                               action="ops.shop_closed", target=ctx.organisation.name)
    await session.commit()


async def reopen_shop(session: AsyncSession, ctx: Ctx) -> None:
    """Owner reopen: closed -> active only, never suspended -> active."""
    if ctx.organisation.is_demo or ctx.user.is_demo:
        raise ShopError("Demo account: reopening is disabled in the demo sandbox.")
    result = await session.execute(
        update(Organisation)
        .where(Organisation.id == ctx.org_id, Organisation.status == "closed")
        .values(status="active")
    )
    if result.rowcount != 1:
        await session.commit()  # no-op update; keeps loaded objects usable
        raise ShopError("Only a closed organisation can be reopened by its owner.")
    ctx.organisation.status = "active"
    await audit.write(session, organisation_id=ctx.org_id, actor_user_id=ctx.user.id,
                      action="org.reopened", target=ctx.organisation.name)
    await audit.write_platform(session, actor_user_id=ctx.user.id,
                               action="ops.shop_reopened", target=ctx.organisation.name)
    await session.commit()


async def user_by_email(session: AsyncSession, email: str) -> User | None:
    # Find a user by email, ignoring case and surrounding spaces.
    return (
        await session.execute(select(User).where(func.lower(User.email) == normalise_email(email)))
    ).scalar_one_or_none()


async def _create_registration(
    session: AsyncSession, *, org_name: str, email: str, password: str, location_name: str,
    settings: Settings, location_address: str | None = None,
    logo: tuple[bytes, str] | None = None, first_kiosk: dict | None = None,
    allow_reserved_demo: bool = False,
) -> tuple[User, Organisation, Kiosk | None, str | None]:
    """User, organisation, signing key, owner, first location and the
    optional first kiosk, in one transaction.

    Everything is validated by the caller before this runs and again
    here where the columns demand it, so a refused wizard step creates
    nothing at all. No operator is involved: this is NFR-04.
    """
    if not valid_email(email):
        raise RegistrationError("Enter a valid email address.")
    email = normalise_email(email)
    if await user_by_email(session, email) is not None:
        raise RegistrationError("This email is already registered. Sign in instead.")
    # The column holds 120 characters and the table rejects anything shorter than
    # two. Check here so a long name is a form error, not a database error.
    org_name = org_name.strip()
    if is_reserved_demo_name(org_name) and not allow_reserved_demo:
        raise RegistrationError("That organisation name is reserved for the demo.")
    if not 2 <= len(org_name) <= 120:
        raise RegistrationError("The organisation name must be 2 to 120 characters.")
    location_name = location_name.strip()
    if not 1 <= len(location_name) <= 120:
        raise RegistrationError("The first location must be 1 to 120 characters.")
    location_address = (location_address or "").strip() or None
    if location_address is not None and len(location_address) > 200:
        raise RegistrationError("The location address must be at most 200 characters.")
    if first_kiosk is not None:
        kiosk_name = str(first_kiosk.get("name", "")).strip()
        if not 1 <= len(kiosk_name) <= 120:
            raise RegistrationError("The kiosk name must be 1 to 120 characters.")
        first_kiosk = {**first_kiosk, "name": kiosk_name}
    # Seeded demo accounts use the public, labelled demo password; every
    # password chosen through a form must meet the strength rule.
    if not allow_reserved_demo:
        problem = passwords.check_strength(password)
        if problem:
            raise RegistrationError(problem)

    org = Organisation(id=new_id(), name=org_name, status="active")
    if logo is not None:
        org.logo_image, org.logo_mime = logo
        org.logo_updated_at = datetime.now(timezone.utc)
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
    try:
        await session.flush()
    except IntegrityError:
        # Two requests raced with the same email (case and whitespace are
        # the same address): the unique lower(email) index decides, and
        # the loser gets the same plain message, with nothing created.
        await session.rollback()
        raise RegistrationError("This email is already registered. Sign in instead.")

    session.add(Membership(id=new_id(), organisation_id=org.id, user_id=user.id, role="owner"))
    location = Location(
        id=new_id(), organisation_id=org.id, name=location_name,
        address=location_address,
    )
    session.add(location)
    await session.flush()

    kiosk = None
    kiosk_secret = None
    if first_kiosk is not None:
        kiosk_secret = keys.new_kiosk_secret()
        kiosk = Kiosk(
            id=new_id(), location_id=location.id, organisation_id=org.id,
            name=first_kiosk["name"],
            secret_hash=keys.kiosk_secret_hash(kiosk_secret), status="active",
            amount_mode="customer",
            max_amount_minor=first_kiosk.get("max_amount_minor"),
            amount_presets=first_kiosk.get("presets") or [],
            background_scene=first_kiosk.get("scene") or None,
            context_type=first_kiosk.get("context_type") or "none",
            context_label=first_kiosk.get("context_label") or None,
        )
        session.add(kiosk)
        await session.flush()

    await audit.write(session, organisation_id=org.id, actor_user_id=user.id,
                      action="org.created", target=org.name)
    await audit.write(session, organisation_id=org.id, actor_user_id=user.id,
                      action="signing_key.created", target=org.name)
    if kiosk is not None:
        await audit.write(session, organisation_id=org.id, actor_user_id=user.id,
                          action="kiosk.enrolled",
                          target=f"{location.name} / {kiosk.name}")
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise RegistrationError("This email is already registered. Sign in instead.")
    return user, org, kiosk, kiosk_secret


async def register(
    session: AsyncSession, *, org_name: str, email: str, password: str, location_name: str,
    settings: Settings, allow_reserved_demo: bool = False,
) -> tuple[User, Organisation]:
    # Simple registration with no logo or kiosk; returns the user and organisation.
    user, org, _kiosk, _secret = await _create_registration(
        session, org_name=org_name, email=email, password=password,
        location_name=location_name, settings=settings,
        allow_reserved_demo=allow_reserved_demo,
    )
    return user, org


async def register_wizard(
    session: AsyncSession, *, org_name: str, email: str, password: str,
    location_name: str, settings: Settings,
    location_address: str | None = None,
    logo: tuple[bytes, str] | None = None,
    first_kiosk: dict | None = None,
) -> tuple[User, Organisation, Kiosk | None, str | None]:
    """The step-by-step registration wizard, created atomically."""
    return await _create_registration(
        session, org_name=org_name, email=email, password=password,
        location_name=location_name, settings=settings,
        location_address=location_address, logo=logo, first_kiosk=first_kiosk,
    )


# ------------------------------------------------------------------ invitations
async def invite(
    session: AsyncSession, ctx: Ctx, *, email: str, role: str, location_ids: list[str],
    settings: Settings,
) -> tuple[Invitation, str]:
    if ctx.organisation.is_demo or ctx.user.is_demo:
        raise InviteError("Demo account: invitations are disabled in the demo sandbox.")
    if ctx.role != "owner":
        raise InviteError("Only an owner can invite members.")
    if ctx.organisation.status != "active":
        raise InviteError("Invitations are disabled while the organisation is not active.")
    role = role.strip().lower()
    if not valid_email(email):
        raise InviteError("Enter a valid email address.")
    email = normalise_email(email)
    if role not in ROLES:
        raise InviteError("Choose a role.")
    if role in {"manager", "viewer"} and not location_ids:
        raise InviteError("Choose at least one location for a manager or a viewer.")
    if role == "owner":
        location_ids = []
    # The same location sent twice is one link, not a primary-key clash.
    location_ids = list(dict.fromkeys(location_ids))

    # A demo / operator / demo-exempt account must not be invited into
    # a real organisation: it would enter password-only. It needs a
    # separate real account with mandatory TOTP. An existing active
    # member needs no invitation either.
    existing_user = await user_by_email(session, email)
    if existing_user is not None:
        if is_exempt_account(existing_user):
            raise InviteError(
                "Demo and operator accounts cannot join a real organisation. "
                "Use a separate real account with two-factor authentication."
            )
        member = (
            await session.execute(
                select(Membership).where(
                    Membership.organisation_id == ctx.org_id,
                    Membership.user_id == existing_user.id,
                    Membership.deactivated_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        if member is not None:
            raise InviteError("That person already belongs to this organisation.")

    # a location id from another organisation must not be attached
    if location_ids:
        owned = set(
            (
                await session.execute(
                    select(Location.id).where(
                        Location.organisation_id == ctx.org_id, Location.id.in_(location_ids),
                        Location.status == "active",
                    )
                )
            ).scalars()
        )
        if owned != set(location_ids):
            raise InviteError("Choose active locations from this organisation.")

    # One live link per person: a new invitation burns older pending
    # invitations for the same email in this organisation.
    await session.execute(
        update(Invitation)
        .where(
            Invitation.organisation_id == ctx.org_id,
            func.lower(Invitation.email) == email,
            Invitation.used_at.is_(None),
        )
        .values(used_at=datetime.now(timezone.utc))
    )

    raw = token(32)
    invitation = Invitation(
        id=new_id(), organisation_id=ctx.org_id, email=email, role=role,
        token_hash=sha256(raw), invited_by=ctx.user.id,
        expires_at=datetime.now(timezone.utc) + timedelta(hours=settings.invite_ttl_hours),
    )
    session.add(invitation)
    await session.flush()
    for location_id in location_ids:
        session.add(InvitationLocation(invitation_id=invitation.id, location_id=location_id))

    await audit.write(session, organisation_id=ctx.org_id, actor_user_id=ctx.user.id,
                      action="member.invited", target=email)
    await session.commit()
    return invitation, raw


async def list_invitations(session: AsyncSession, ctx: Ctx) -> list[Invitation]:
    """Pending invitations of this organisation, newest first."""
    return list(
        (
            await session.execute(
                select(Invitation)
                .where(
                    Invitation.organisation_id == ctx.org_id,
                    Invitation.used_at.is_(None),
                    Invitation.expires_at > datetime.now(timezone.utc),
                )
                .order_by(Invitation.created_at.desc())
            )
        ).scalars()
    )


async def revoke_invitation(session: AsyncSession, ctx: Ctx, invitation_id: str) -> None:
    """Burn a pending invitation. Owner only, scoped to the organisation.

    Revoking is the same conditional burn as accepting: whichever
    update lands first wins, so a revoked link can never be accepted
    and an accepted link cannot be revoked after the fact.
    """
    if ctx.organisation.is_demo or ctx.user.is_demo:
        raise InviteError("Demo account: invitations are disabled in the demo sandbox.")
    if ctx.role != "owner":
        raise InviteError("Only an owner can revoke invitations.")
    invitation = (
        await session.execute(
            select(Invitation).where(
                Invitation.id == invitation_id,
                Invitation.organisation_id == ctx.org_id,
            )
        )
    ).scalar_one_or_none()
    if invitation is None:
        raise not_found()
    result = await session.execute(
        update(Invitation)
        .where(Invitation.id == invitation.id, Invitation.used_at.is_(None))
        .values(used_at=datetime.now(timezone.utc))
    )
    if result.rowcount != 1:
        await session.commit()  # no-op update; keeps loaded objects usable
        raise InviteError("This invitation is no longer pending.")
    await audit.write(session, organisation_id=ctx.org_id, actor_user_id=ctx.user.id,
                      action="member.invite_revoked", target=invitation.email)
    await session.commit()


async def invitation_by_token(session: AsyncSession, raw: str) -> Invitation | None:
    # Find an invitation by the raw link token (only its hash is stored).
    return (
        await session.execute(select(Invitation).where(Invitation.token_hash == sha256(raw)))
    ).scalar_one_or_none()


def invitation_open(invitation: Invitation | None, now: datetime | None = None) -> bool:
    # True when the invitation exists, is unused and not past its expiry.
    now = now or datetime.now(timezone.utc)
    expires_at = invitation.expires_at if invitation else None
    if expires_at is not None and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return invitation is not None and invitation.used_at is None and expires_at > now


async def invitation_locations(session: AsyncSession, invitation_id: str) -> list[str]:
    # Location ids attached to one pending invitation.
    return list(
        (
            await session.execute(
                select(InvitationLocation.location_id).where(
                    InvitationLocation.invitation_id == invitation_id
                )
            )
        ).scalars()
    )


async def invitation_refusal(
    session: AsyncSession, invitation: Invitation, user: User | None,
) -> str | None:
    """Why this invitation must not be accepted now, or None.

    Checks the state around the link, not only the link itself:
    the organisation must be active, the inviter must still be an
    active owner of it, a demo/operator account must not enter a
    real organisation, an active member gains nothing, and a member
    deactivated after the link was issued is not resurrected by it
    (a fresh invitation issued after deactivation is the owner's
    deliberate way back). Locations must still be active here.
    """
    if not invitation_open(invitation):
        return "This invitation is not valid any more."
    organisation = await session.get(Organisation, invitation.organisation_id)
    if organisation is None or organisation.status != "active":
        return "This organisation is not active, so the invitation cannot be accepted."
    inviter_membership = (
        await session.execute(
            select(Membership).where(
                Membership.organisation_id == invitation.organisation_id,
                Membership.user_id == invitation.invited_by,
                Membership.role == "owner",
                Membership.deactivated_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    inviter = await session.get(User, invitation.invited_by)
    if inviter_membership is None or inviter is None or (
        not organisation.is_demo and is_exempt_account(inviter)
    ):
        return "The person who sent this invitation can no longer invite members."
    if user is not None:
        if not organisation.is_demo and is_exempt_account(user):
            return (
                "Demo and operator accounts cannot join a real organisation. "
                "Use a separate real account with two-factor authentication."
            )
        existing = (
            await session.execute(
                select(Membership).where(
                    Membership.organisation_id == invitation.organisation_id,
                    Membership.user_id == user.id,
                )
            )
        ).scalar_one_or_none()
        if existing is not None and existing.deactivated_at is None:
            return "You already belong to this organisation."
        if existing is not None and existing.deactivated_at is not None:
            deactivated_at = existing.deactivated_at
            if deactivated_at.tzinfo is None:
                deactivated_at = deactivated_at.replace(tzinfo=timezone.utc)
            created_at = invitation.created_at
            if created_at is not None and created_at.tzinfo is None:
                created_at = created_at.replace(tzinfo=timezone.utc)
            if created_at is None or created_at <= deactivated_at:
                return "This invitation was issued before your access was removed."
    location_ids = await invitation_locations(session, invitation.id)
    if location_ids:
        active = set(
            (
                await session.execute(
                    select(Location.id).where(
                        Location.organisation_id == invitation.organisation_id,
                        Location.id.in_(location_ids),
                        Location.status == "active",
                    )
                )
            ).scalars()
        )
        if active != set(location_ids):
            return "A location in this invitation is no longer available."
    return None


async def burn_invitation(session: AsyncSession, invitation: Invitation) -> bool:
    """Conditionally mark an invitation used. True when this call won."""
    result = await session.execute(
        update(Invitation)
        .where(
            Invitation.id == invitation.id,
            Invitation.used_at.is_(None),
            Invitation.expires_at > datetime.now(timezone.utc),
        )
        .values(used_at=datetime.now(timezone.utc))
    )
    return result.rowcount == 1


async def accept_invite(
    session: AsyncSession, *, invitation: Invitation, user: User,
) -> Membership:
    """Attach an existing account to the inviting organisation.

    Single use is a conditional update, claimed before anything is
    granted, so parallel accepts get exactly one membership. A
    refusal after the claim (suspended organisation, inviter gone,
    already a member, exempt account) burns the link: it cannot be
    replayed later when the state happens to look better.
    """
    if not await burn_invitation(session, invitation):
        await session.commit()  # no-op update; keeps loaded objects usable
        raise InviteError("This invitation is not valid any more.")
    # The claim is in this transaction; re-read state under it. The
    # refusal check sees used_at set by us, so check openness first
    # by clearing it in memory only for the helper.
    claimed_at = datetime.now(timezone.utc)
    invitation.used_at = None
    refusal = await invitation_refusal(session, invitation, user)
    invitation.used_at = claimed_at
    if refusal is not None:
        await session.commit()  # the burn stands
        raise InviteError(refusal)

    existing = (
        await session.execute(
            select(Membership).where(
                Membership.organisation_id == invitation.organisation_id,
                Membership.user_id == user.id,
            )
        )
    ).scalar_one_or_none()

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

    await session.flush()
    await audit.write(session, organisation_id=invitation.organisation_id, actor_user_id=user.id,
                      action="member.invite_accepted", target=user.email)
    await session.commit()
    return membership


async def memberships_of(session: AsyncSession, user_id: str) -> list[Membership]:
    # Active memberships of one user in any organisation.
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
    # Load a membership of this organisation, or answer 404.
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
    # Number of active owners; the last one cannot be removed or demoted.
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
    # Change one member's role, but never the last owner's.
    if ctx.organisation.is_demo or ctx.user.is_demo:
        raise InviteError("Demo account: member changes are disabled in the demo sandbox.")
    if role not in ROLES:
        raise InviteError("Choose a role.")
    membership = await _scoped_membership(session, ctx, membership_id)
    if membership.user_id == ctx.user.id:
        raise InviteError("You cannot change your own role.")
    if membership.role == "owner" and role != "owner":
        if await _owner_count(session, ctx.org_id) <= 1:
            raise InviteError("An organisation needs at least one owner.")
    member_user = await session.get(User, membership.user_id)
    member_target = member_user.email if member_user is not None else "Team member"
    membership.role = role
    await audit.write(session, organisation_id=ctx.org_id, actor_user_id=ctx.user.id,
                      action="member.role_changed", target=member_target)
    await session.commit()


async def deactivate_member(session: AsyncSession, ctx: Ctx, membership_id: str) -> None:
    # Turn off a member's access at once; history is kept.
    if ctx.organisation.is_demo or ctx.user.is_demo:
        raise InviteError("Demo account: member changes are disabled in the demo sandbox.")
    membership = await _scoped_membership(session, ctx, membership_id)
    if membership.user_id == ctx.user.id:
        raise InviteError("You cannot deactivate yourself.")
    if membership.role == "owner" and await _owner_count(session, ctx.org_id) <= 1:
        raise InviteError("An organisation needs at least one owner.")
    member_user = await session.get(User, membership.user_id)
    member_target = member_user.email if member_user is not None else "Team member"
    membership.deactivated_at = datetime.now(timezone.utc)
    await audit.write(session, organisation_id=ctx.org_id, actor_user_id=ctx.user.id,
                      action="member.deactivated", target=member_target)
    await session.commit()
