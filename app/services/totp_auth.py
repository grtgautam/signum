"""Mandatory TOTP at sign-in and first-time setup (FR-28, FR-29, SEC-16).

Every real organisation sign-in needs the password and a code, every
time; an organisation account that has not enrolled yet is forced
through setup before any session exists. There are exactly two
exemptions, both labelled in the interface, the privacy page and the
manual: a seeded demo account that is not enrolled
(User.totp_exempt), and the platform operator, who signs in to /ops
with the password only.

One place for every door: registration, normal sign-in, operator
sign-in, choosing an organisation and accepting an invitation all
finish through the same helper in routes/auth.py, and the code itself
is checked here.

Single use is enforced by conditional updates, not by reading first:
a TOTP step is accepted only by the update that moves totp_last_step
forward, and a recovery code only by the update that marks it used.
Two parallel requests with the same code therefore get one success.

Failures count separately from password failures and lock only the
code step for a few minutes. The caller commits.
"""

from datetime import datetime, timedelta, timezone

from sqlalchemy import case, delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..ids import new_id
from ..models import Membership, RecoveryCode, User
from ..security import totp as totp_security
from ..settings import Settings


def is_locked(user: User, now: datetime | None = None) -> bool:
    # True while the account's TOTP lock is still active.
    if user.totp_locked_until is None:
        return False
    locked_until = user.totp_locked_until
    if locked_until.tzinfo is None:
        locked_until = locked_until.replace(tzinfo=timezone.utc)
    return locked_until > (now or datetime.now(timezone.utc))


async def register_failure(session: AsyncSession, user: User) -> bool:
    """Atomically reserve one code attempt. False when locked out.

    The increment happens before the code is checked, in one
    conditional update, so parallel guesses cannot all read the same
    counter and slip past the limit: at most MAX_FAILURES attempts are
    ever reserved, then the lock applies. A success resets the count.
    """
    now = datetime.now(timezone.utc)
    # An expired lock clears the counter first.
    await session.execute(
        update(User)
        .where(User.id == user.id, User.totp_locked_until.is_not(None),
               User.totp_locked_until <= now)
        .values(totp_failed_attempts=0, totp_locked_until=None)
    )
    result = await session.execute(
        update(User)
        .where(
            User.id == user.id,
            User.totp_failed_attempts < totp_security.MAX_FAILURES,
            or_(User.totp_locked_until.is_(None), User.totp_locked_until <= now),
        )
        .values(
            totp_failed_attempts=User.totp_failed_attempts + 1,
            totp_locked_until=case(
                (User.totp_failed_attempts + 1 >= totp_security.MAX_FAILURES,
                 now + timedelta(minutes=totp_security.LOCK_MINUTES)),
                else_=User.totp_locked_until,
            ),
        )
        .returning(User.totp_failed_attempts)
    )
    reserved = result.scalar_one_or_none()
    await session.flush()
    await session.refresh(user)
    return reserved is not None


async def _register_success(session: AsyncSession, user: User) -> None:
    # Reset the TOTP failure count and lock after a good code.
    await session.execute(
        update(User).where(User.id == user.id).values(
            totp_failed_attempts=0, totp_locked_until=None
        )
    )
    await session.flush()
    await session.refresh(user)


async def check_code(
    session: AsyncSession, user: User, code: str, settings: Settings,
    *, allow_recovery: bool = True,
) -> bool:
    """True when the code is accepted and consumed. Caller commits."""
    if not user.totp_enabled or is_locked(user):
        return False
    if not await register_failure(session, user):
        return False
    cleaned = (code or "").strip()

    if len(cleaned.replace(" ", "")) == totp_security.DIGITS and cleaned.replace(" ", "").isdigit():
        try:
            secret = totp_security.decrypt_secret(
                user.totp_secret_enc, settings.kek, user_id=user.id, purpose="active"
            )
        except Exception:
            return False
        step = totp_security.verify(secret, cleaned)
        if step is None:
            return False
        # Replay protection: only the request that moves the stored
        # step forward wins. The same code again, in this window or a
        # later one, updates nothing and is refused.
        result = await session.execute(
            update(User)
            .where(
                User.id == user.id,
                or_(User.totp_last_step.is_(None), User.totp_last_step < step),
            )
            .values(totp_last_step=step)
        )
        if result.rowcount != 1:
            return False
        await _register_success(session, user)
        return True

    if allow_recovery and totp_security.looks_like_recovery(cleaned):
        result = await session.execute(
            update(RecoveryCode)
            .where(
                RecoveryCode.user_id == user.id,
                RecoveryCode.code_hash == totp_security.recovery_hash(cleaned),
                RecoveryCode.used_at.is_(None),
            )
            .values(used_at=datetime.now(timezone.utc))
        )
        if result.rowcount != 1:
            return False
        await _register_success(session, user)
        return True

    return False


# ------------------------------------------------------------ the gate
def is_exempt(user: User) -> bool:
    """A labelled TOTP exemption that is actually usable.

    The operator exemption does not apply to a demo account: a
    seeded demo user who also carries is_operator (old seed) is a
    demo user, not the operator.
    """
    return bool(user.totp_exempt) or bool(
        user.is_operator and not user.is_demo and not user.totp_demo_exempt
    )


def gate(user: User, settings: Settings) -> str | None:
    """What this account still owes after its password, or None.

    "code" for an enrolled organisation account, "setup" for an
    organisation account that has not enrolled yet, and None only
    for the two labelled exemptions -- a seeded demo account that is
    not enrolled, and the operator (password only) -- or while the
    FEATURE_TOTP emergency switch is off. There is no password-only
    door for a real organisation account.
    """
    if not settings.feature_totp or is_exempt(user):
        return None
    return "code" if user.totp_enabled else "setup"


def session_allowed(user: User, settings: Settings) -> bool:
    """May an existing session cookie be used at all?

    A session issued before TOTP became mandatory (or before an
    account was enrolled) must not keep opening the dashboard: a real
    account that is not enrolled has to sign in again and finish
    setup. Enrolled accounts, seeded-demo-exempt accounts and the
    operator pass; the code itself is asked at sign-in, before the
    session is issued.
    """
    return (not settings.feature_totp or user.totp_enabled or is_exempt(user))


SETUP_INCOMPLETE = (
    "Organisation setup is not complete. Sign in to the dashboard and "
    "finish two-factor authentication setup first."
)


async def organisation_ready(
    session: AsyncSession, organisation_id: str, settings: Settings
) -> bool:
    """True when an active owner of the organisation can sign in.

    The registration wizard creates the first kiosk before the owner
    finishes mandatory TOTP setup. Until at least one active owner has
    confirmed the authenticator (or carries a labelled exemption, such
    as the seeded demo account), the organisation is still half set up
    and its kiosks must not show payment codes.
    """
    if not settings.feature_totp:
        return True
    owners = (
        await session.execute(
            select(User)
            .join(Membership, Membership.user_id == User.id)
            .where(
                Membership.organisation_id == organisation_id,
                Membership.role == "owner",
                Membership.deactivated_at.is_(None),
            )
        )
    ).scalars()
    return any(session_allowed(owner, settings) for owner in owners)


# ---------------------------------------------------------- enrolment
class EnrolmentError(Exception):
    """Setup cannot be confirmed; the message is safe to show."""


def pending_secret(user: User, settings: Settings) -> bytes | None:
    """The unconfirmed setup secret, while it is still valid."""
    expires = user.totp_pending_expires_at
    if expires is not None and expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    if (user.totp_pending_secret_enc is None or expires is None
            or expires <= datetime.now(timezone.utc)):
        return None
    try:
        return totp_security.decrypt_secret(
            user.totp_pending_secret_enc, settings.kek,
            user_id=user.id, purpose="pending",
        )
    except Exception:
        return None


async def start_pending(session: AsyncSession, user: User,
                        settings: Settings) -> bytes:
    """Create (or replace) the unconfirmed setup secret. Caller commits.

    Replacing the pending secret never touches the active one, so an
    abandoned reset leaves the old authenticator and recovery codes
    working until the new setup is confirmed.
    """
    secret = totp_security.new_secret()
    user.totp_pending_secret_enc = totp_security.encrypt_secret(
        secret, settings.kek, user_id=user.id, purpose="pending"
    )
    user.totp_pending_expires_at = datetime.now(timezone.utc) + timedelta(
        minutes=totp_security.PENDING_ENROL_MINUTES
    )
    await session.flush()
    return secret


async def confirm_pending(session: AsyncSession, user: User, code: str,
                          settings: Settings) -> list[str]:
    """Confirm setup with a code from the new app. Caller commits.

    Returns the new recovery codes, shown once. Raises EnrolmentError
    with a safe message when the setup expired, the account is locked
    or the code is wrong; guessing counts towards the same lockout as
    sign-in codes, reserved atomically before the code is checked.
    On success the active secret and recovery codes are replaced as
    one step and every other session is revoked by the caller-visible
    session_version bump.
    """
    secret = pending_secret(user, settings)
    if secret is None:
        raise EnrolmentError("This setup has expired. Start again.")
    if is_locked(user) or not await register_failure(session, user):
        raise EnrolmentError(
            "Too many wrong codes. Wait a few minutes and start again."
        )
    step = totp_security.verify(secret, code)
    if step is None:
        raise EnrolmentError(
            "That code is not correct. Check the app and try the next code."
        )
    user.totp_secret_enc = totp_security.encrypt_secret(
        secret, settings.kek, user_id=user.id, purpose="active"
    )
    user.totp_pending_secret_enc = None
    user.totp_pending_expires_at = None
    user.totp_enabled_at = datetime.now(timezone.utc)
    # The enrolment code itself can never be replayed at sign-in.
    user.totp_last_step = step
    user.totp_failed_attempts = 0
    user.totp_locked_until = None
    codes = totp_security.new_recovery_codes()
    await session.execute(delete(RecoveryCode).where(RecoveryCode.user_id == user.id))
    for recovery in codes:
        session.add(RecoveryCode(
            id=new_id(), user_id=user.id,
            code_hash=totp_security.recovery_hash(recovery),
        ))
    user.session_version += 1
    await session.flush()
    return codes
