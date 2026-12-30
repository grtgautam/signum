"""Operator console (FR-20, FR-30, FR-31, SEC-14, SEC-17).

The console lists organisations, can suspend or reactivate one, and shows
per-organisation aggregates: approved volume through the simulated gateway,
the issued-scanned-paid funnel, active kiosks, locations and members,
security events, last activity, the pricing plan and its estimated
subscription value. Those are per-organisation aggregates plus organisation
and estate metadata (name, id, status, plan label, member counts by role,
kiosk/location counts, storage, audit-action count, signing-key age); it
never reads a payment reference, a description, a context value, an address
or a tenant staff email, so it never shows who paid or what for. Platform
totals are non-demo only, with demo activity in a separate subtotal, and
search filters the rows only, never the totals.
Plan changes are audited as platform rows. No billing is connected and no
plan limit is enforced.
"""

import time
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_session
from ..deps import operator_user
from ..models import AuditLog, Organisation, User
from ..security import sessions
from ..services import audit, events, ops_metrics, plans
from ..settings import get_settings
from ..templating import form_page, templates

router = APIRouter(prefix="/ops")
legacy = APIRouter(prefix="/operator", include_in_schema=False)
STARTED = time.time()


def _csrf(request: Request, token: str) -> None:
    # Every operator POST must carry the token from the signed-in session.
    sessions.require_csrf(sessions.load(request, get_settings().session_secret), token)


@router.get("/signin")
async def signin_page(request: Request):
    # The operator sign-in form. No session yet, so it uses a one-time form token.
    return form_page(
        request, "operator/signin.html",
        {"settings": get_settings(), "error": None},
    )


@router.get("")
@router.get("/")
async def index(
    request: Request, window: str = ops_metrics.DEFAULT_WINDOW,
    sort: str = ops_metrics.DEFAULT_SORT, q: str = "",
    user: User = Depends(operator_user),
    session: AsyncSession = Depends(get_session),
):
    """Main operator console: organisation table, platform totals and recent operator actions."""
    report = await ops_metrics.collect(session, window=window, sort=sort, search=q)
    # Small live check for the database status light on the page.
    db_ok = True
    db_ms = 0.0
    started = time.perf_counter()
    try:
        await session.execute(text("SELECT 1"))
        db_ms = (time.perf_counter() - started) * 1000
    except Exception:
        db_ok = False

    # Platform rows carry no organisation: they are the actions of the operator.
    # Aggregates only: never a tenant staff email. The actor is shown
    # by account id and old targets are redacted on the way out.
    # The last 40 operator actions: sign-ins, shop status changes and plan changes.
    entries = list((
        await session.execute(
            select(AuditLog)
            .where(AuditLog.organisation_id.is_(None))
            .order_by(AuditLog.created_at.desc())
            .limit(40)
        )
    ).scalars())
    action_labels = {
        "ops.signin": "Signed in to the operator console",
        "user.totp_enabled": "Enabled two-factor authentication",
        "user.totp_reset": "Reset two-factor authentication",
        "user.totp_recovery_regenerated": "Regenerated recovery codes",
        "ops.plan_changed": "Changed plan label",
        "ops.shop_suspended": "Suspended organisation",
        "ops.shop_resumed": "Reactivated organisation",
        "ops.shop_reopened": "Reopened organisation",
        "ops.shop_closed": "Closed organisation",
    }
    # Show the operator's email as the actor, never tenant staff emails.
    actor_ids = {entry.actor_user_id for entry in entries if entry.actor_user_id}
    actor_emails = {}
    if actor_ids:
        actor_emails = dict(
            (
                await session.execute(
                    select(User.id, User.email).where(
                        User.id.in_(actor_ids),
                        User.is_operator.is_(True),
                        User.is_demo.is_(False),
                    )
                )
            ).all()
        )
    log_rows = []
    for entry in entries:
        raw_target = audit.redact_emails(entry.target or "")
        # Plan changes store "old -> new · org id · org name": keep the
        # readable old -> new and the organisation name, drop the raw id.
        target = audit.strip_id_parts(raw_target) if raw_target else ""
        if entry.action == "ops.plan_changed":
            parts = [part.strip() for part in raw_target.split("·")]
            if len(parts) >= 3:
                target = f"{parts[0]} · {parts[-1]}"
        elif entry.action in {"ops.signin", "user.totp_enabled", "user.totp_reset",
                              "user.totp_recovery_regenerated"}:
            # Old rows stored the internal account ID as the target.
            if audit.looks_like_id(raw_target):
                target = ""
        else:
            target = target or raw_target
        log_rows.append({
            "created_at": entry.created_at,
            "action": action_labels.get(entry.action, "Operator action"),
            "target": target,
            "actor": actor_emails.get(entry.actor_user_id, "Operator")
                      if entry.actor_user_id else "System",
        })

    data = sessions.load(request, get_settings().session_secret)
    return templates.TemplateResponse(
        request, "operator/list.html",
        {
            "settings": get_settings(),
            "user": user,
            "report": report,
            "rows": report.rows,
            "totals": report.totals,
            "demo_totals": report.demo_totals,
            "window": report.window,
            "sort": report.sort,
            "q": q,
            "windows": ops_metrics.WINDOWS,
            "window_labels": ops_metrics.WINDOW_LABELS,
            "sorts": ops_metrics.SORTS,
            "sort_labels": ops_metrics.SORT_LABELS,
            "plans": plans.PLANS,
            "plan_keys": plans.PLAN_KEYS,
            "limit_text": plans.limit_text,
            "db_ok": db_ok,
            "db_ms": round(db_ms, 2),
            "uptime_minutes": int((time.time() - STARTED) / 60),
            "now": datetime.now(timezone.utc),
            "log_rows": log_rows,
            "security_labels": events.LABELS,
            "csrf": data.csrf if data else "",
        },
    )


async def _set_status(session, org_id: str, status: str, user: User) -> RedirectResponse:
    """Suspend or reactivate one organisation. Shared by the two POST routes below."""
    org = (
        await session.execute(select(Organisation).where(Organisation.id == org_id))
    ).scalar_one_or_none()
    if org is None:
        from ..access import not_found

        raise not_found()
    if org.is_demo:
        raise HTTPException(
            status_code=403, detail="Demo organisations cannot be changed from /ops."
        )
    # Guarded transitions: suspend only an active shop, reactivate
    # only a suspended or closed one. The conditional update makes
    # the check and the change one step.
    allowed_from = ("active",) if status == "suspended" else ("suspended", "closed")
    was_closed = org.status == "closed"
    result = await session.execute(
        update(Organisation)
        .where(Organisation.id == org.id, Organisation.status.in_(allowed_from))
        .values(status=status)
    )
    if result.rowcount != 1:
        await session.commit()  # no-op update; keeps loaded objects usable
        raise HTTPException(status_code=409, detail="That status change is not allowed.")
    org.status = status
    await audit.write(
        session, organisation_id=org.id, actor_user_id=user.id,
        action="org.suspended" if status == "suspended" else "org.reactivated",
        target=org.name,
    )
    if status == "suspended":
        platform_action = "ops.shop_suspended"
    else:
        platform_action = "ops.shop_reopened" if was_closed else "ops.shop_resumed"
    await audit.write_platform(
        session, actor_user_id=user.id, action=platform_action, target=org.name
    )
    await session.commit()
    return RedirectResponse("/ops", status_code=303)


@router.post("/organisations/{org_id}/suspend")
async def suspend(
    request: Request, org_id: str, csrf: str = Form(""),
    user: User = Depends(operator_user), session: AsyncSession = Depends(get_session),
):
    """Operator action: suspend an active organisation."""
    _csrf(request, csrf)
    return await _set_status(session, org_id, "suspended", user)


@router.post("/organisations/{org_id}/reactivate")
async def reactivate(
    request: Request, org_id: str, csrf: str = Form(""),
    user: User = Depends(operator_user), session: AsyncSession = Depends(get_session),
):
    """Operator action: reactivate a suspended or closed organisation."""
    _csrf(request, csrf)
    return await _set_status(session, org_id, "active", user)


@router.post("/organisations/{org_id}/plan")
async def set_plan(
    request: Request, org_id: str, plan: str = Form(""), csrf: str = Form(""),
    user: User = Depends(operator_user), session: AsyncSession = Depends(get_session),
):
    """Assign a pricing plan label (FR-31). Operator only, CSRF, audited.

    The plan is a proposal label: changing it starts no billing and
    enforces no limit.
    """
    _csrf(request, csrf)
    if not plans.is_valid_plan(plan):
        raise HTTPException(status_code=400, detail="unknown plan")
    org = (
        await session.execute(select(Organisation).where(Organisation.id == org_id))
    ).scalar_one_or_none()
    if org is None:
        from ..access import not_found

        raise not_found()
    if org.is_demo:
        raise HTTPException(
            status_code=403, detail="Demo organisations cannot be changed from /ops."
        )
    old_plan = org.plan
    if plan == old_plan:
        # A no-op save changes nothing, so it writes no audit row.
        return RedirectResponse("/ops", status_code=303)
    org.plan = plan
    # Transition and organisation id first: audit targets are truncated to
    # 120 characters, and a long organisation name must not push the
    # old -> new plan (or the id) out of the stored row. The name goes
    # last and is the only part that may be cut.
    await audit.write_platform(
        session, actor_user_id=user.id, action="ops.plan_changed",
        target=f"{old_plan} -> {plan} · {org.id} · {org.name}",
    )
    await session.commit()
    return RedirectResponse("/ops", status_code=303)


# ------------------------------------------------------------------ old paths
# The console used to live at /operator. Old bookmarks and thesis links are
# sent to the new /ops address with a permanent redirect.
@legacy.get("")
@legacy.get("/")
async def legacy_index():
    # Old /operator address now goes to /ops.
    return RedirectResponse("/ops", status_code=308)


@legacy.get("/signin")
async def legacy_signin():
    # Old /operator/signin address now goes to /ops/signin.
    return RedirectResponse("/ops/signin", status_code=308)
