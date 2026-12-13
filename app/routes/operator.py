"""Operator console (FR-20, SEC-14).

The console lists organisations and can suspend or reactivate one. It does not
read tenant records: the list carries a name, an id, a status and a date, and
nothing about payments, staff or kiosks. Platform health is a count of
organisations and a database check, not a view into a tenant.
"""

import time
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_session
from ..deps import operator_user
from ..models import AuditLog, Kiosk, Organisation, User
from ..security import sessions
from ..services import audit
from ..settings import get_settings
from ..templating import form_page, templates

router = APIRouter(prefix="/ops")
legacy = APIRouter(prefix="/operator", include_in_schema=False)
STARTED = time.time()


def _csrf(request: Request, token: str) -> None:
    sessions.require_csrf(sessions.load(request, get_settings().session_secret), token)


@router.get("/signin")
async def signin_page(request: Request):
    return form_page(
        request, "operator/signin.html",
        {"settings": get_settings(), "error": None},
    )


@router.get("")
@router.get("/")
async def index(
    request: Request, user: User = Depends(operator_user),
    session: AsyncSession = Depends(get_session),
):
    orgs = list(
        (await session.execute(select(Organisation).order_by(Organisation.created_at))).scalars()
    )
    db_ok = True
    db_ms = 0.0
    started = time.perf_counter()
    try:
        await session.execute(text("SELECT 1"))
        db_ms = (time.perf_counter() - started) * 1000
    except Exception:
        db_ok = False

    total_kiosks = (
        await session.execute(select(func.count()).select_from(Kiosk))
    ).scalar_one()

    # Platform rows carry no organisation: they are the actions of the operator.
    log_rows = (
        await session.execute(
            select(AuditLog, User.email)
            .outerjoin(User, User.id == AuditLog.actor_user_id)
            .where(AuditLog.organisation_id.is_(None))
            .order_by(AuditLog.created_at.desc())
            .limit(40)
        )
    ).all()

    data = sessions.load(request, get_settings().session_secret)
    return templates.TemplateResponse(
        request, "operator/list.html",
        {
            "settings": get_settings(),
            "user": user,
            "orgs": orgs,
            "total_kiosks": total_kiosks,
            "db_ok": db_ok,
            "db_ms": round(db_ms, 2),
            "uptime_minutes": int((time.time() - STARTED) / 60),
            "now": datetime.now(timezone.utc),
            "log_rows": log_rows,
            "csrf": data.csrf if data else "",
        },
    )


async def _set_status(session, org_id: str, status: str, user: User) -> RedirectResponse:
    org = (
        await session.execute(select(Organisation).where(Organisation.id == org_id))
    ).scalar_one_or_none()
    if org is None:
        from ..access import not_found

        raise not_found()
    was_closed = org.status == "closed"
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
    _csrf(request, csrf)
    return await _set_status(session, org_id, "suspended", user)


@router.post("/organisations/{org_id}/reactivate")
async def reactivate(
    request: Request, org_id: str, csrf: str = Form(""),
    user: User = Depends(operator_user), session: AsyncSession = Depends(get_session),
):
    _csrf(request, csrf)
    return await _set_status(session, org_id, "active", user)


# ------------------------------------------------------------------ old paths
@legacy.get("")
@legacy.get("/")
async def legacy_index():
    return RedirectResponse("/ops", status_code=308)


@legacy.get("/signin")
async def legacy_signin():
    return RedirectResponse("/ops/signin", status_code=308)
