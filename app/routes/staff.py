"""Standalone staff check page.

The standalone page lives outside the dashboard: it has its own minimal
layout and one big exact-match search box. It accepts a normal signed-in
session: password plus authenticator code for real accounts (seeded demo
accounts are password-only). There is no shared-tablet device path.
The search is POST only (the plate never lands in the URL), rate limited,
demo allowed, and audited without the checked value.
"""

from dataclasses import dataclass
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import access
from ..access import Ctx, scoped
from ..db import get_session
from ..deps import current_user, get_session_data, require_user
from ..models import Location
from ..security import limits, sessions
from ..services import audit, kiosk_context, staff_check
from ..settings import get_settings
from ..templating import templates
from .dash import _clean_context_type, _clean_query

router = APIRouter()


@dataclass
class StaffAuth:
    ctx: Ctx


async def staff_auth(
    request: Request, session: AsyncSession = Depends(get_session),
) -> StaffAuth:
    """Require a normal signed-in session for the standalone page.

    The user is re-read from the database, so the role and location scope
    are always current.
    """
    data = await get_session_data(request)
    if data is None:
        raise HTTPException(status_code=401, detail="sign in")
    user = await current_user(request, session, data)
    if user is None:
        raise HTTPException(status_code=401, detail="sign in")
    try:
        user = await require_user(user)
        ctx = await access.resolve(session, user, data.organisation_id)
    except HTTPException:
        raise HTTPException(status_code=401, detail="sign in")
    access.require_demo_mutation_allowed(ctx, request.method, request.url.path)
    request.state.ctx = ctx
    return StaffAuth(ctx=ctx)


def _render(
    request: Request, auth: StaffAuth, *, status_code: int = 200,
    options: list[dict] | None = None, **extra,
):
    # Build the staff-check page context.
    settings = get_settings()
    data = sessions.load(request, settings.session_secret)
    csrf_value = data.csrf if data else ""
    context_options = options or []
    context_type = extra.pop("context_type", "") or ""
    if not context_type and context_options:
        context_type = context_options[0]["value"]
    if not context_type:
        context_type = "parking_plate"
    context_label = staff_check.label_from_options(context_options, context_type)
    choice = staff_check.context_choice(context_type, context_label)
    base = {
        "settings": settings,
        "ctx": auth.ctx,
        "user": auth.ctx.user,
        "csrf": csrf_value,
        "context_options": context_options,
        "context_labels": {
            option["value"]: option["label"] for option in context_options
        },
        "context_label": choice["label"],
        "context_placeholder": choice["placeholder"],
        "context_help": choice["help"],
        "context_example": choice["example"],
        "context_inputmode": choice["inputmode"],
        "vilnius_time": staff_check.vilnius_time,
        "vilnius_clock": staff_check.vilnius_clock,
        "check_locations": [],
        "selected_location": "",
        "context_type": context_type,
        "value": "",
        "display_value": "",
        "result": None,
        "error": None,
        "today": datetime.now(timezone.utc),
    }
    base.update(extra)
    return templates.TemplateResponse(
        request, "staff/check.html", base, status_code=status_code
    )


async def _check_locations(session: AsyncSession, ctx: Ctx) -> list[Location]:
    # Only the locations this user is allowed to check.
    stmt = scoped(ctx, select(Location), Location.organisation_id).order_by(
        Location.name
    )
    if not ctx.is_owner:
        stmt = stmt.where(Location.id.in_(sorted(ctx.location_ids) or [""]))
    return list((await session.execute(stmt)).scalars())


async def _resolve_location(session: AsyncSession, ctx: Ctx, location_id: str):
    # A chosen location must be in the allowed list; an empty id means all of them.
    locations = await _check_locations(session, ctx)
    selected = (location_id or "").strip()
    if selected and selected not in {location.id for location in locations}:
        raise access.not_found()
    return locations, selected


@router.get("/staff-check")
async def staff_check_page(
    request: Request, location_id: str = "", context_type: str = "",
    auth: StaffAuth = Depends(staff_auth),
    session: AsyncSession = Depends(get_session),
):
    """The standalone staff check form. Never takes the value from the URL."""
    key = f"{auth.ctx.org_id}:{auth.ctx.user.id}"
    if not limits.allow("staff_check_page", key):
        raise HTTPException(status_code=429, detail="Too many checks. Try again later.")
    locations, selected = await _resolve_location(session, auth.ctx, location_id)
    options = await staff_check.context_options(session, auth.ctx)
    allowed = {option["value"] for option in options}
    kind = context_type if context_type in allowed else options[0]["value"]
    return _render(
        request, auth, options=options, check_locations=locations,
        selected_location=selected, context_type=kind,
    )


@router.post("/staff-check")
async def staff_check_search(
    request: Request, context_type: str = Form("parking_plate"),
    value: str = Form(""), location_id: str = Form(""), csrf: str = Form(""),
    auth: StaffAuth = Depends(staff_auth),
    session: AsyncSession = Depends(get_session),
):
    """Exact staff check by POST only: CSRF, rate limited, audited.

    The audit row carries the state, type and result count, never the
    plate or order value.
    """
    data = await get_session_data(request)
    sessions.require_csrf(data, csrf)
    locations, selected = await _resolve_location(session, auth.ctx, location_id)
    options = await staff_check.context_options(session, auth.ctx)
    kind = _clean_context_type(context_type)
    query = _clean_query(value)
    key = f"{auth.ctx.org_id}:{auth.ctx.user.id}"
    if not limits.allow("staff_check", key):
        raise HTTPException(status_code=429, detail="Too many checks. Try again later.")
    if not kind:
        return _render(
            request, auth, options=options, status_code=400,
            check_locations=locations, selected_location=selected,
            context_type=options[0]["value"], value=query,
            error="Choose what you are checking from the list.",
        )
    label = staff_check.label_from_options(options, kind)
    try:
        snapshot = kiosk_context.validate_value(kind, label, query)
    except kiosk_context.ContextError as exc:
        return _render(
            request, auth, options=options, status_code=400,
            check_locations=locations, selected_location=selected,
            context_type=kind, value=query, error=str(exc),
        )
    result = await staff_check.check(
        session, auth.ctx, context_type=kind,
        value=snapshot.context_value if snapshot else query,
        location_id=selected,
    )
    await audit.write(
        session, organisation_id=auth.ctx.org_id, actor_user_id=auth.ctx.user.id,
        action="check.searched",
        target=(
            f"exact check: state={result.state}, type={kind}, "
            f"results={len(result.payments)}, "
            f"scope={'one location' if selected else 'all my locations'}"
        ),
    )
    await session.commit()
    display_value = ""
    if query:
        display_value = kiosk_context.display_value(
            kind,
            kiosk_context.search_candidates(query)[-1]
            if kind == "parking_plate" else query.strip(),
        )
    return _render(
        request, auth, options=options, check_locations=locations,
        selected_location=selected, context_type=kind, value=query,
        display_value=display_value, result=result,
    )
