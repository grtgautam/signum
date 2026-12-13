"""Registration, sign-in, sign-out and invitation acceptance (FR-14, FR-16)."""

from sqlalchemy import select

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_session
from ..deps import current_user
from ..ids import new_id, token
from ..models import Organisation, User
from ..security import limits, passwords, sessions
from ..security.sessions import CsrfError
from ..services import audit, orgs
from ..settings import get_settings
from ..templating import form_page, templates

router = APIRouter()


def _ip(request: Request) -> str:
    return request.client.host if request.client else "0.0.0.0"


def _check_form(request: Request, form_token: str | None) -> None:
    """Sign-in, registration and invitation acceptance carry their own token."""
    if not sessions.check_form(
        get_settings().session_secret, request.cookies.get(sessions.FORM_COOKIE), form_token
    ):
        raise CsrfError("CSRF token missing or wrong")


def _used_token(response):
    """A token works once: drop it when the form succeeds."""
    response.delete_cookie(sessions.FORM_COOKIE, path="/")
    return response


def _issue_session(request: Request, response, user: User, organisation_id: str | None) -> None:
    settings = get_settings()
    sessions.issue(
        response, user_id=user.id, organisation_id=organisation_id,
        csrf=token(24), secret=settings.session_secret, secure=settings.is_prod,
    )


@router.get("/register")
async def register_form(request: Request):
    return form_page(request, "auth/register.html", {"settings": get_settings(), "error": None})


@router.post("/register")
async def register_submit(
    request: Request,
    org_name: str = Form(...),
    email: str = Form(...),
    password: str = Form(...),
    location_name: str = Form(...),
    csrf: str = Form(""),
    session: AsyncSession = Depends(get_session),
):
    settings = get_settings()
    _check_form(request, csrf)
    if not limits.allow("register", _ip(request)):
        return form_page(
            request, "auth/register.html",
            {"settings": settings, "error": "Too many registrations from this address. Try again later."},
            status_code=429,
        )
    try:
        user, org = await orgs.register(
            session, org_name=org_name, email=email, password=password,
            location_name=location_name, settings=settings,
        )
    except orgs.RegistrationError as exc:
        return form_page(
            request, "auth/register.html", {"settings": settings, "error": str(exc)}, status_code=400
        )

    response = RedirectResponse("/app", status_code=303)
    _issue_session(request, response, user, org.id)
    return _used_token(response)


@router.get("/signin")
async def signin_form(request: Request, next: str = "/app"):
    return form_page(
        request, "auth/signin.html", {"settings": get_settings(), "error": None, "next": next}
    )


@router.post("/signin")
async def signin_submit(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
    csrf: str = Form(""),
    session: AsyncSession = Depends(get_session),
):
    settings = get_settings()
    _check_form(request, csrf)
    ip = _ip(request)
    if not limits.allow("signin", ip):
        return form_page(
            request, "auth/signin.html",
            {"settings": settings, "error": "Too many attempts. Try again in 15 minutes.", "next": "/app"},
            status_code=429,
        )

    user = await orgs.user_by_email(session, email)
    generic = "Email or password is not correct."
    if user is None or not await passwords.verify_password_async(user.password_hash, password):
        if user is not None:
            passwords.register_failure(user, settings.login_max_failures, settings.login_lock_minutes)
            await session.commit()
        return form_page(
            request, "auth/signin.html", {"settings": settings, "error": generic, "next": "/app"},
            status_code=400,
        )
    if passwords.is_locked(user):
        return form_page(
            request, "auth/signin.html",
            {"settings": settings, "error": "This account is locked for a few minutes.", "next": "/app"},
            status_code=423,
        )

    passwords.register_success(user)
    await session.commit()

    if user.is_operator:
        await audit.write_platform(
            session, actor_user_id=user.id, action="ops.signin", target=user.email
        )
        await session.commit()
        response = RedirectResponse("/ops", status_code=303)
        _issue_session(request, response, user, None)
        return _used_token(response)

    memberships = await orgs.memberships_of(session, user.id)
    if not memberships:
        return form_page(
            request, "auth/signin.html",
            {"settings": settings, "error": "This account has no organisation yet.", "next": "/app"},
            status_code=400,
        )

    # A shop that the owner closed takes no new session. The owner reaches the
    # closed page through the session that is already open, and reopens it there.
    rows = (
        await session.execute(
            select(Organisation.id, Organisation.status).where(
                Organisation.id.in_([m.organisation_id for m in memberships])
            )
        )
    ).all()
    open_ids = {org_id for org_id, status in rows if status != "closed"}
    open_memberships = [m for m in memberships if m.organisation_id in open_ids]
    if not open_memberships:
        return form_page(
            request, "auth/signin.html",
            {"settings": settings,
             "error": "This shop is closed. Ask the owner or the operator to reopen it.",
             "next": "/app"},
            status_code=403,
        )
    if len(open_memberships) == 1:
        response = RedirectResponse("/app", status_code=303)
        _issue_session(request, response, user, open_memberships[0].organisation_id)
        return _used_token(response)

    response = RedirectResponse("/signin/choose", status_code=303)
    _issue_session(request, response, user, None)
    return _used_token(response)


@router.get("/signout")
async def signout_page(request: Request):
    settings = get_settings()
    data = sessions.load(request, settings.session_secret)
    return templates.TemplateResponse(
        request, "auth/signout.html",
        {"settings": settings, "signed_in": data is not None,
         "csrf": data.csrf if data else ""},
    )


@router.post("/signout")
async def signout_submit(request: Request, csrf: str = Form("")):
    data = sessions.load(request, get_settings().session_secret)
    sessions.require_csrf(data, csrf)
    response = RedirectResponse("/signout", status_code=303)
    sessions.clear(response)
    return response


@router.get("/signin/choose")
async def choose_form(
    request: Request, user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    data = sessions.load(request, get_settings().session_secret)
    if user is None or data is None:
        return RedirectResponse("/signin", status_code=303)
    memberships = await orgs.memberships_of(session, user.id)
    names = {}
    if memberships:
        rows = (
            await session.execute(
                select(Organisation).where(
                    Organisation.id.in_([m.organisation_id for m in memberships])
                )
            )
        ).scalars()
        names = {o.id: o.name for o in rows}
    if len(memberships) == 1:
        organisation = await session.get(Organisation, memberships[0].organisation_id)
        if organisation is None or organisation.status == "closed":
            return RedirectResponse("/signin", status_code=303)
        response = RedirectResponse("/app", status_code=303)
        _issue_session(request, response, user, memberships[0].organisation_id)
        return response
    return templates.TemplateResponse(
        request, "auth/choose.html",
        {"settings": get_settings(), "memberships": memberships, "names": names,
         "csrf": data.csrf, "user": user},
    )


@router.post("/signin/choose")
async def choose_submit(
    request: Request, organisation_id: str = Form(...), csrf: str = Form(""),
    session: AsyncSession = Depends(get_session),
):
    data = sessions.load(request, get_settings().session_secret)
    if data is None:
        return RedirectResponse("/signin", status_code=303)
    sessions.require_csrf(data, csrf)
    user = await session.get(User, data.user_id)
    memberships = await orgs.memberships_of(session, user.id) if user else []
    if organisation_id not in {m.organisation_id for m in memberships}:
        return RedirectResponse("/signin", status_code=303)
    organisation = await session.get(Organisation, organisation_id)
    if organisation is None or organisation.status == "closed":
        return RedirectResponse("/signin", status_code=303)
    response = RedirectResponse("/app", status_code=303)
    _issue_session(request, response, user, organisation_id)
    return response


@router.get("/invite/{raw_token}")
async def invite_form(request: Request, raw_token: str, session: AsyncSession = Depends(get_session)):
    settings = get_settings()
    invitation = await orgs.invitation_by_token(session, raw_token)
    if not orgs.invitation_open(invitation):
        return form_page(
            request, "auth/invite.html",
            {"settings": settings, "invitation": None, "token": raw_token,
             "error": "This invitation is not valid any more."},
            status_code=404,
        )
    existing = await orgs.user_by_email(session, invitation.email)
    return form_page(
        request, "auth/invite.html",
        {"settings": settings, "invitation": invitation, "error": None, "token": raw_token,
         "existing_user": existing},
    )


@router.post("/invite/{raw_token}")
async def invite_accept(
    request: Request, raw_token: str, password: str = Form(""), csrf: str = Form(""),
    session: AsyncSession = Depends(get_session),
):
    settings = get_settings()
    _check_form(request, csrf)
    if not limits.allow("invite_accept", _ip(request)):
        return form_page(
            request, "auth/invite.html",
            {"settings": settings, "invitation": None, "token": raw_token,
             "error": "Too many attempts. Try again in a minute."},
            status_code=429,
        )

    invitation = await orgs.invitation_by_token(session, raw_token)
    if not orgs.invitation_open(invitation):
        return form_page(
            request, "auth/invite.html",
            {"settings": settings, "invitation": None, "token": raw_token,
             "error": "This invitation is not valid any more."},
            status_code=404,
        )

    user = await orgs.user_by_email(session, invitation.email)
    if user is None:
        problem = passwords.check_strength(password)
        if problem:
            return form_page(
                request, "auth/invite.html",
                {"settings": settings, "invitation": invitation, "token": raw_token,
                 "error": problem, "existing_user": None},
                status_code=400,
            )
        user = User(id=new_id(), email=invitation.email,
                    password_hash=await passwords.hash_password_async(password))
        session.add(user)
        await session.commit()
    elif not await passwords.verify_password_async(user.password_hash, password or ""):
        # an existing account must prove it owns the address
        return form_page(
            request, "auth/invite.html",
            {"settings": settings, "invitation": invitation, "token": raw_token,
             "error": "Enter the password of the existing account.", "existing_user": user},
            status_code=400,
        )

    try:
        membership = await orgs.accept_invite(session, invitation=invitation, user=user)
    except orgs.InviteError as exc:
        return form_page(
            request, "auth/invite.html",
            {"settings": settings, "invitation": invitation, "token": raw_token,
             "error": str(exc), "existing_user": user},
            status_code=400,
        )
    response = RedirectResponse("/app", status_code=303)
    _issue_session(request, response, user, membership.organisation_id)
    return _used_token(response)
