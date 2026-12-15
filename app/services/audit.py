"""Append-only audit log (SEC-14).

Nothing in this application updates or deletes an audit row. The module offers
one function, and the caller commits with the transaction it is auditing.
"""

from sqlalchemy.ext.asyncio import AsyncSession

from ..ids import new_id
from ..models import AuditLog

ACTIONS = {
    "org.created", "org.suspended", "org.reactivated", "org.closed", "org.reopened",
    "location.created", "location.renamed", "location.deactivated",
    "location.address_changed",
    "kiosk.enrolled", "kiosk.disabled", "kiosk.revoked", "kiosk.secret_rotated",
    "kiosk.settings_updated", "kiosk.background_updated", "kiosk.background_removed",
    "member.invited", "member.role_changed", "member.deactivated",
    "signing_key.created",
    # platform rows: organisation_id is NULL, the actor is the operator
    "ops.signin", "ops.shop_suspended", "ops.shop_resumed",
    "ops.shop_closed", "ops.shop_reopened",
}


async def write(
    session: AsyncSession, *, organisation_id: str | None, actor_user_id: str | None,
    action: str, target: str | None = None,
) -> None:
    session.add(
        AuditLog(
            id=new_id(), organisation_id=organisation_id, actor_user_id=actor_user_id,
            action=action, target=target[:120] if target is not None else None,
        )
    )


async def write_platform(
    session: AsyncSession, *, actor_user_id: str | None, action: str,
    target: str | None = None,
) -> None:
    """An operator action. No tenant owns it, so organisation_id is NULL."""
    await write(
        session, organisation_id=None, actor_user_id=actor_user_id,
        action=action, target=target,
    )
