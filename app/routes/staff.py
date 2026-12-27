"""Standalone staff check page and trusted staff-check devices.

The standalone page lives outside the dashboard: it has its own minimal
layout and one big exact-match search box. It accepts either a normal
signed-in session or the trusted-device cookie. The cookie only opens
this page, for its own organisation and the enrolling user's live role
and location scope; the middleware in main.py refuses it on every other
route. The search is POST only (the plate never lands in the URL),
rate limited, demo allowed, and audited without the checked value.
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
from ..ids import constant_time_eq, signed
from ..models import Location, TrustedDevice, User
from ..security import limits, sessions
from ..services import audit, kiosk_context, staff_check, trusted_devices
from ..settings import get_settings
from ..templating import templates
from .dash import _clean_context_type, _clean_query

router = APIRouter()



@dataclass
class StaffAuth:
    ctx: Ctx
    device: TrustedDevice | None = None
    creator: User | None = None


async def staff_auth(
    request: Request, session: AsyncSession = Depends(get_session),
) -> StaffAuth:
    """A normal session first, then the trusted-device cookie.

    The installing user is re-read from the database in both cases, so
    the role and location scope are always current.
    """
    data = await get_session_data(request)
    if data is not None:
        user = await current_user(request, session, data)
        if user is not None:
            ctx = None
            try:
                user = await require_user(user)
                ctx = await access.resolve(session, user, data.organisation_id)
            except HTTPException:
                ctx = None
            if ctx is not None:
                access.require_demo_mutation_allowed(
                    ctx, request.method, request.url.path
                )
                request.state.ctx = ctx
                return StaffAuth(ctx=ctx)
    refused = False
    try:
        found = await trusted_devices.resolve(session, request)
    except trusted_devices.DeviceRefused:
        found = None
        refused = True
    if found is not None:
        device, ctx, creator = found
        request.state.ctx = ctx
        request.state.user = ctx.user
        return StaffAuth(ctx=ctx, device=device, creator=creator)
    if refused:
        raise trusted_devices.DeviceRefused()
    raise HTTPException(status_code=401, detail="sign in")


def _render(
    request: Request, auth: StaffAuth, *, status_code: int = 200,
    options: list[dict] | None = None, **extra,
):
    # Build the staff-check page context.
    # A device gets its own signed CSRF value; a signed-in user reuses the session one.
    settings = get_settings()
    data = sessions.load(request, settings.session_secret)
    if auth.device is not None:
        csrf_value = signed(
            settings.session_secret, "staff-check-device", auth.device.id
        )
    else:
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
        "device": auth.device,
        "device_creator": auth.creator,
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
        "enrolled": None,
        "enrolled_by": None,
        "can_enroll": (
            auth.device is None
            and auth.ctx.role in trusted_devices.ENROLL_ROLES
            and data is not None
            and data.amr == "totp"
        ),
        "today": datetime.now(timezone.utc),
    }
    base.update(extra)
    return templates.TemplateResponse(
        request, "staff/check.html", base, status_code=status_code
    )


async def _check_locations(session: AsyncSession, ctx: Ctx) -> list[Location]:
    # Only the locations this user or device is allowed to check.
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


async def _touch_device(session: AsyncSession, auth: StaffAuth, line: str) -> None:
    # Record that a trusted device opened the page. A normal session writes nothing.
    if auth.device is None:
        return
    auth.device.last_used_at = datetime.now(timezone.utc)
    await audit.write(
        session, organisation_id=auth.ctx.org_id, actor_user_id=auth.ctx.user.id,
        action="check.device_used",
        target=f"device {auth.device.id} ({auth.device.label}): {line}",
    )
    await session.commit()


@router.get("/staff-check")
async def staff_check_page(
    request: Request, location_id: str = "", context_type: str = "",
    auth: StaffAuth = Depends(staff_auth),
    session: AsyncSession = Depends(get_session),
):
    """The standalone staff check form. Never takes the value from the URL."""
    key = f"{auth.ctx.org_id}:{auth.ctx.user.id}"
    if not limits.allow("staff_device_use", f"{key}:{'device' if auth.device else 'session'}"):
        raise HTTPException(status_code=429, detail="Too many checks. Try again later.")
    locations, selected = await _resolve_location(session, auth.ctx, location_id)
    options = await staff_check.context_options(session, auth.ctx)
    allowed = {option["value"] for option in options}
    kind = context_type if context_type in allowed else options[0]["value"]
    if auth.device is not None:
        await _touch_device(session, auth, "page opened")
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
    plate or order value. A trusted device adds one device-use audit
    row with the device id and label only, never the raw token.
    """
    settings = get_settings()
    if auth.device is not None:
        expected = signed(
            settings.session_secret, "staff-check-device", auth.device.id
        )
        if not csrf or not constant_time_eq(expected, csrf):
            raise sessions.CsrfError("CSRF token missing or wrong")
    else:
        data = await get_session_data(request)
        sessions.require_csrf(data, csrf)
    locations, selected = await _resolve_location(session, auth.ctx, location_id)
    options = await staff_check.context_options(session, auth.ctx)
    kind = _clean_context_type(context_type)
    query = _clean_query(value)
    key = f"{auth.ctx.org_id}:{auth.ctx.user.id}"
    allowed = limits.allow("staff_check", key)
    if auth.device is not None:
        allowed = limits.allow("staff_device_use", f"{key}:device") and allowed
    if not allowed:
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
    if auth.device is not None:
        auth.device.last_used_at = datetime.now(timezone.utc)
        await audit.write(
            session, organisation_id=auth.ctx.org_id,
            actor_user_id=auth.ctx.user.id,
            action="check.device_used",
            target=(
                f"device {auth.device.id} ({auth.device.label}): "
                f"state={result.state}, type={kind}, results={len(result.payments)}"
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


@router.post("/staff-check/device")
async def enroll_device(
    request: Request, label: str = Form(trusted_devices.DEFAULT_LABEL),
    csrf: str = Form(""), session: AsyncSession = Depends(get_session),
):
    """Trust this device for staff check: owner or manager, full TOTP session."""
    settings = get_settings()
    data = await get_session_data(request)
    user = await current_user(request, session, data)
    if user is None or data is None:
        if request.cookies.get(trusted_devices.COOKIE):
            # A trusted device may not enroll another device, nor change
            # anything: enrollment needs a full password + TOTP session.
            raise HTTPException(
                status_code=403,
                detail="A trusted device cannot enrol another device.",
            )
        raise HTTPException(status_code=401, detail="sign in")
    user = await require_user(user)
    sessions.require_csrf(data, csrf)
    if data.amr != "totp":
        # Demo/password-only sessions must not create a device that skips
        # the second factor.
        raise HTTPException(
            status_code=403,
            detail="Sign in with your password and authenticator code before you trust this device.",
        )
    ctx = await access.resolve(session, user, data.organisation_id)
    access.require_demo_mutation_allowed(ctx, request.method, request.url.path)
    access.require(ctx, *trusted_devices.ENROLL_ROLES)
    if not limits.allow("staff_device_admin", f"{ctx.org_id}:{ctx.user.id}"):
        raise HTTPException(status_code=429, detail="Too many changes. Try again later.")
    device, raw = await trusted_devices.enroll(
        session, ctx, label,
        current_token=request.cookies.get(trusted_devices.COOKIE),
    )
    await audit.write(
        session, organisation_id=ctx.org_id, actor_user_id=ctx.user.id,
        action="check.device_enrolled", target=f"{device.label} · {device.id}",
    )
    await session.commit()
    auth = StaffAuth(ctx=ctx)
    locations, selected = await _resolve_location(session, ctx, "")
    options = await staff_check.context_options(session, ctx)
    response = _render(
        request, auth, options=options, check_locations=locations,
        selected_location=selected, enrolled=device, enrolled_by=ctx.user,
    )
    response.set_cookie(
        trusted_devices.COOKIE, raw,
        max_age=trusted_devices.COOKIE_MAX_AGE,
        httponly=True, samesite="lax", secure=settings.is_prod,
        path=trusted_devices.COOKIE_PATH,
    )
    return response
