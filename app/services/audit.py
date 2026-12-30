"""Append-only audit log (SEC-14).

Nothing in this application updates or deletes an audit row. The module offers
one function, and the caller commits with the transaction it is auditing.
"""

import re

from sqlalchemy.ext.asyncio import AsyncSession

from ..ids import new_id
from ..models import AuditLog

ACTIONS = {
    "org.created", "org.suspended", "org.reactivated", "org.closed", "org.reopened",
    "location.created", "location.renamed", "location.deactivated",
    "location.address_changed",
    "kiosk.enrolled", "kiosk.disabled", "kiosk.enabled", "kiosk.revoked",
    "kiosk.secret_rotated",
    "kiosk.settings_updated", "kiosk.background_updated", "kiosk.background_removed",
    "transactions.exported",
    "member.invited", "member.invite_accepted", "member.invite_revoked",
    "member.role_changed", "member.deactivated",
    "check.searched",
    "signing_key.created",
    # platform rows: organisation_id is NULL, the actor is the operator
    "ops.signin", "ops.shop_suspended", "ops.shop_resumed",
    "ops.shop_closed", "ops.shop_reopened", "ops.plan_changed",
    # account security, platform rows because no tenant owns the account
    "user.totp_enabled", "user.totp_reset", "user.totp_recovery_regenerated",
}


def _truncate_target(target: str | None) -> str | None:
    """Fit the 120-wide column even where it counts bytes, not characters.

    A target such as "free -> business · <id> · <long name>" is
    120 characters but more than 120 UTF-8 bytes (each middle dot is
    two), so a plain [:120] slice still overflows a byte-counting
    database and the whole audited change fails to commit.
    """
    if target is None:
        return None
    return target.encode("utf-8")[:120].decode("utf-8", "ignore")


async def write(
    session: AsyncSession, *, organisation_id: str | None, actor_user_id: str | None,
    action: str, target: str | None = None,
) -> None:
    # Append one audit row in the caller's transaction.
    session.add(
        AuditLog(
            id=new_id(), organisation_id=organisation_id, actor_user_id=actor_user_id,
            action=action, target=_truncate_target(target),
        )
    )


_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def redact_emails(text: str | None) -> str | None:
    """Strip email addresses from a platform-audit target.

    The operator console is aggregates only: it must never show a
    tenant staff email, including in old rows written before this
    rule. Tenant audit rows keep the email; only the owner of that
    organisation sees them.
    """
    if text is None:
        return None
    return _EMAIL.sub("[redacted]", text)


# Internal row IDs are Crockford base32, 12 characters (see app/ids.py).
_INTERNAL_ID = re.compile(r"[0-9A-HJKMNP-TV-Z]{12}")


def looks_like_id(value: str | None) -> bool:
    """True when the whole value is an internal row ID."""
    return bool(value and _INTERNAL_ID.fullmatch(value.strip()))


def strip_id_parts(text: str | None) -> str | None:
    """Remove middle-dot target parts that are only an internal ID.

    Old audit rows sometimes stored "Label · ID" or "old -> new · ID · Name".
    New rows store human-readable names; this keeps old rows readable without
    exposing an internal ID.
    """
    if text is None:
        return None
    # Older staff-check rows wrote "device <ID> (<label>): ...".
    text = re.sub(
        r"(?<![A-Za-z0-9])device\s+[0-9A-HJKMNP-TV-Z]{12}\s+\(([^)]+)\)",
        r"\1",
        text,
    )
    parts = [part.strip() for part in text.split("·")]
    kept = [part for part in parts if part and not _INTERNAL_ID.fullmatch(part)]
    return " · ".join(kept)


async def write_platform(
    session: AsyncSession, *, actor_user_id: str | None, action: str,
    target: str | None = None,
) -> None:
    """An operator action. No tenant owns it, so organisation_id is NULL.

    Targets are redacted here, at the one write door, so no caller
    can put a tenant staff email into the operator-visible log.
    """
    await write(
        session, organisation_id=None, actor_user_id=actor_user_id,
        action=action, target=redact_emails(target),
    )
