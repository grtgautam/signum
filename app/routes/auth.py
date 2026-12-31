"""Registration, sign-in, sign-out and invitation acceptance.

FR-14, FR-16, and mandatory TOTP (FR-28, FR-29, SEC-16). Every door
-- registration, sign-in, operator sign-in, organisation choice and
invitation acceptance -- finishes through _finish_signin, so a real
organisation account cannot reach the dashboard or organisation
choice with the password alone: an enrolled account owes its code at
every sign-in, and an account that has not enrolled yet owes the
whole first-time setup. The only exemptions, both labelled in the
interface, are a seeded demo account that is not enrolled and the
operator, who signs in to /ops with the password only.
"""

import segno
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_session
from ..deps import current_user
from ..ids import new_id, token
from ..models import Organisation, User
from ..security import limits, passwords, sessions
from ..security import totp as totp_security
from ..security.ip import client_address
from ..security.sessions import CsrfError
from ..services import audit, events, kiosk_context, kiosks, orgs, screen, totp_auth
from ..settings import get_settings
from ..templating import form_page, templates

router = APIRouter()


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


def _safe_next(value: str | None) -> str:
    """A local path to land on after sign-in; anything else goes to /app."""
    if not isinstance(value, str):
        return "/app"
    value = value.strip()
    if not value.startswith("/") or value.startswith("//") or "\\" in value:
        return "/app"
    if len(value) > 300 or any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return "/app"
    return value


async def _invitation_org_name(session: AsyncSession, invitation) -> str:
    """The organisation name shown on the invitation page, never the raw ID."""
    if invitation is None:
        return ""
    organisation = await session.get(Organisation, invitation.organisation_id)
    return organisation.name if organisation is not None else ""


def _issue_session(request: Request, response, user: User, organisation_id: str | None,
                   amr: str = "password") -> None:
    # Put the signed session cookie on the response. amr records how the
    # session was earned: "totp" after a code or setup, else "password".
    settings = get_settings()
    sessions.issue(
        response, user_id=user.id, organisation_id=organisation_id,
        csrf=token(24), secret=settings.session_secret, secure=settings.is_prod,
        version=user.session_version, amr=amr,
    )


async def _finish_signin(session: AsyncSession, request: Request, user: User,
                         organisation_id: str | None, destination: str,
                         next_path: str | None = None):
    """The one exit from every password door (SEC-16).

    A real organisation account gets a purpose-bound pending cookie
    and either the code page (already enrolled) or the forced setup
    page (not
    enrolled yet), never a session. The pending value names where the
    sign-in was heading, so finishing the code or setup step cannot
    be steered to a different organisation or console than the
    password step chose. Only the two labelled exemptions -- a seeded
    demo account that is not enrolled, and the operator -- or the
    FEATURE_TOTP emergency switch being off, let the password alone
    through.
    """
    settings = get_settings()
    # Separation of exemptions, checked at the one exit: a demo or
    # operator account never lands in a real organisation, and a
    # demo account never lands in /ops, whatever door it came through.
    if destination == "ops" and (user.is_demo or user.totp_demo_exempt):
        raise HTTPException(status_code=403, detail="operator only")
    if destination == "app" and organisation_id and orgs.is_exempt_account(user):
        organisation = await session.get(Organisation, organisation_id)
        if organisation is not None and not organisation.is_demo:
            raise HTTPException(
                status_code=403,
                detail="Demo and operator accounts cannot enter a real organisation.",
            )
    # A next path only applies to the console (for example /staff-check);
    # the operator console and the organisation choice have their own target.
    wanted = _safe_next(next_path) if destination == "app" and next_path else None
    stage = totp_auth.gate(user, settings)
    if stage is not None:
        target = "/signin/totp" if stage == "code" else "/signin/totp/setup"
        response = RedirectResponse(target, status_code=303)
        sessions.clear(response)
        sessions.issue_pending(
            response, user_id=user.id, organisation_id=organisation_id,
            destination=destination, version=user.session_version,
            secret=settings.session_secret, secure=settings.is_prod,
            stage=stage, next_path=wanted,
        )
        return response
    if destination == "ops":
        await audit.write_platform(
            session, actor_user_id=user.id, action="ops.signin", target="Operator console"
        )
        await session.commit()
    target = wanted or {"app": "/app", "ops": "/ops", "choose": "/signin/choose"}[destination]
    response = RedirectResponse(target, status_code=303)
    sessions.clear_pending(response)
    _issue_session(request, response, user, organisation_id)
    return response


def _register_step(error: str | None) -> int:
    """Which wizard step an error belongs to, so the form reopens there
    with the typed answers kept instead of always restarting at step 1."""
    text = (error or "").lower()
    if "terms" in text:
        return 5
    if any(word in text for word in ("email", "password", "account")):
        return 1
    if any(word in text for word in (
        "kiosk", "preset", "amount", "context", "label", "maximum", "duration",
        "price", "plate", "order number", "table",
    )):
        return 4
    if any(word in text for word in ("location", "address")):
        return 3
    if any(word in text for word in (
        "organisation", "business type", "logo", "image", "reserved",
    )):
        return 2
    return 1


def _register_page(request, *, error=None, values=None, status_code=200):
    # Render the registration wizard and reopen it at the step that failed.
    return form_page(
        request, "auth/register.html",
        {"settings": get_settings(), "error": error,
         "templates": orgs.BUSINESS_TEMPLATES, "values": values or {},
         "initial_step": _register_step(error)},
        status_code=status_code,
    )


@router.get("/register")
async def register_form(request: Request):
    """Show the registration wizard at step 1."""
    return _register_page(request)


@router.post("/register/check-email")
async def register_check_email(
    request: Request, session: AsyncSession = Depends(get_session),
):
    """Step-1 email check for the registration wizard.

    Small JSON POST behind the same form token as the wizard and a
    per-address rate limit. The only duplicate answer is the neutral
    message the final submit also uses; nothing else about the account
    is revealed."""
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    email = body.get("email", "")
    form_token = body.get("csrf", "")
    expired = "That form has expired. Reload the page and try again."
    if not isinstance(email, str) or not isinstance(form_token, str):
        return JSONResponse({"ok": False, "error": expired}, status_code=400)
    if not sessions.check_form(
        get_settings().session_secret,
        request.cookies.get(sessions.FORM_COOKIE), form_token,
    ):
        return JSONResponse({"ok": False, "error": expired}, status_code=400)
    if not limits.allow_ip("register_check", client_address(request)):
        return JSONResponse(
            {"ok": False, "error": "Too many email checks. Wait a few minutes and try again."},
            status_code=429,
        )
    if not orgs.valid_email(email):
        return JSONResponse({"ok": False, "error": "Enter a valid email address."})
    if await orgs.user_by_email(session, email) is not None:
        return JSONResponse(
            {"ok": False, "error": "This email is already registered. Sign in instead."}
        )
    return JSONResponse({"ok": True})


@router.post("/register")
async def register_submit(
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    """Step-by-step wizard, submitted once and created atomically.

    Steps: account, organisation (type template and logo), first
    location, optional first kiosk (template presets, editable or
    skipped), review and create. Mandatory TOTP setup follows
    creation, because the authenticator secret is bound to the new
    user; recovery codes are shown there before the dashboard.
    Every wizard field is validated before anything is created, so a
    refused step leaves no half-made organisation behind.
    """
    settings = get_settings()
    form = await request.form()
    _check_form(request, form.get("csrf", ""))

    def text(name, default=""):
        # Form values are strings; anything else (for example a file) is ignored.
        value = form.get(name, default)
        return value if isinstance(value, str) else default

    # First pass: read the plain fields and the repeated preset rows.
    values = {
        name: text(name) for name in (
            "org_name", "email", "email_confirm", "location_name", "location_address",
            "business_type", "kiosk_name", "context_type", "context_label",
            "max_amount",
        )
    }
    values["create_kiosk"] = text("create_kiosk") in {"1", "on", "true"}
    values["agree_terms"] = text("agree_terms") in {"1", "on", "true"}
    # Names are trimmed before validation and storage, so whitespace-only
    # text can never become an organisation, location or kiosk name.
    for name in ("org_name", "location_name", "location_address", "kiosk_name",
                 "max_amount", "context_label"):
        values[name] = values[name].strip()
    values["preset_labels"] = [v for v in form.getlist("preset_label")
                               if isinstance(v, str)]
    values["preset_amounts"] = [v for v in form.getlist("preset_amount")
                                if isinstance(v, str)]
    values["preset_durations"] = [v for v in form.getlist("preset_duration")
                                  if isinstance(v, str)]

    if not limits.allow_ip("register", client_address(request)):
        # Five registrations an hour per address.
        return _register_page(
            request, values=values, status_code=429,
            error="Too many registrations from this address. Try again later.",
        )

    if not values["agree_terms"]:
        # The terms checkbox is mandatory; nothing is created without it.
        return _register_page(
            request, values=values, status_code=400,
            error="Tick the box to agree to the Terms of use.",
        )

    # Confirmation fields stop a typo in an email or password from creating
    # an account the owner cannot get back into. Validated on the server as
    # well as in the browser; old test posts without the fields still work.
    if "email_confirm" in form and (
        values["email_confirm"].strip().lower() != values["email"].strip().lower()
    ):
        return _register_page(
            request, values=values, status_code=400,
            error="The two email addresses do not match.",
        )
    if "confirm_password" in form and text("confirm_password") != text("password"):
        return _register_page(
            request, values=values, status_code=400,
            error="The two passwords do not match.",
        )

    business_type = values["business_type"].strip().lower() or "other"
    # The business type picks the defaults for the first kiosk.
    template = orgs.BUSINESS_TEMPLATES.get(business_type)
    if template is None:
        return _register_page(
            request, values=values, status_code=400,
            error="Choose an organisation type from the list.",
        )

    # Required names are checked on the server as well as in the browser.
    # The wizard reopens the step each error belongs to.
    if not 2 <= len(values["org_name"]) <= 120:
        return _register_page(
            request, values=values, status_code=400,
            error="The organisation name must be 2 to 120 characters.",
        )
    if not 1 <= len(values["location_name"]) <= 120:
        return _register_page(
            request, values=values, status_code=400,
            error="The first location must be 1 to 120 characters.",
        )
    if values["create_kiosk"] and not 1 <= len(values["kiosk_name"]) <= 120:
        return _register_page(
            request, values=values, status_code=400,
            error="The kiosk name must be 1 to 120 characters.",
        )

    # Validate the optional logo and first kiosk before creating
    # anything, so a bad file or preset cannot leave a half-made
    # organisation that then blocks the email address.
    logo = None
    upload = form.get("logo")
    if upload is not None and not isinstance(upload, str) and getattr(upload, "filename", ""):
        # Read at most one byte past the logo limit: this form is
        # unauthenticated, so an oversized upload must be refused by
        # size without first loading all of it into memory.
        raw = await upload.read(screen.MAX_LOGO_BYTES + 1)
        if raw:
            try:
                logo = screen.prepare_logo(raw, filename=upload.filename)
            except screen.ImageError as exc:
                return _register_page(request, values=values, status_code=400,
                                      error=str(exc))

    first_kiosk = None
    if values["create_kiosk"]:
        # Check the preset, context and scene settings now, so a bad
        # value fails before the account is made.
        try:
            # A submitted empty maximum means no explicit cap. Only an old
            # post without the field at all keeps the template default.
            max_amount = values["max_amount"] or None
            if "max_amount" not in form:
                max_amount = template["max_amount"] or None
            amounts = kiosks.parse_amount_settings(
                amount_mode="customer",
                max_amount=max_amount,
                preset_labels=values["preset_labels"],
                preset_amounts=values["preset_amounts"],
                preset_durations=values["preset_durations"],
            )
            context = kiosk_context.parse_context_settings(
                values["context_type"] or template["context_type"],
                values["context_label"] or template["context_label"] or None,
            )
            scene = kiosks.parse_scene(template["scene"] or None)
        except (kiosks.KioskError, kiosk_context.ContextError) as exc:
            return _register_page(request, values=values, status_code=400,
                                  error=str(exc))
        first_kiosk = {
            "name": values["kiosk_name"],
            "max_amount_minor": amounts.max_amount_minor,
            "presets": amounts.presets,
            "context_type": context.context_type,
            "context_label": context.context_label,
            "scene": scene,
        }

    try:
        # One transaction: user, organisation, owner membership, location, key,
        # optional kiosk and the audit rows.
        user, org, kiosk, kiosk_secret = await orgs.register_wizard(
            session, org_name=values["org_name"], email=values["email"],
            password=text("password"), location_name=values["location_name"],
            location_address=values["location_address"] or None,
            logo=logo, first_kiosk=first_kiosk, settings=settings,
        )
    except orgs.RegistrationError as exc:
        return _register_page(request, values=values, status_code=400,
                              error=str(exc))

    if kiosk is not None:
        # The kiosk secret is shown once, before TOTP setup, and is
        # never stored raw or put in a cookie. The pending TOTP setup
        # cookie is issued on this page; no session exists yet.
        response = templates.TemplateResponse(
            request, "auth/register_kiosk.html",
            {"settings": settings, "kiosk": kiosk, "kiosk_secret": kiosk_secret,
             "organisation": org},
        )
        response.headers["Cache-Control"] = "no-store"
        sessions.clear(response)
        sessions.issue_pending(
            response, user_id=user.id, organisation_id=org.id,
            destination="app", version=user.session_version,
            secret=settings.session_secret, secure=settings.is_prod,
            stage="setup",
        )
        return _used_token(response)

    # A new organisation account enrols in TOTP before the dashboard:
    # the same gate as sign-in, with no session until setup, confirm
    # and the recovery codes are done.
    return _used_token(await _finish_signin(session, request, user, org.id, "app"))


@router.get("/signin")
async def signin_form(request: Request, next: str = "/app",
                      session: AsyncSession = Depends(get_session)):
    """Show the sign-in form. next is the local page to open after sign-in."""
    # The demo box is shown only when the seeded demo account really
    # exists here and really carries the demo exemption, so a real
    # installation never advertises a password-only account that is
    # not one.
    demo = await orgs.user_by_email(session, "owner@evertas.test")
    return form_page(
        request, "auth/signin.html",
        {"settings": get_settings(), "error": None, "next": _safe_next(next),
         "demo_exempt": bool(demo and demo.totp_exempt)},
    )


@router.post("/signin")
async def signin_submit(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
    csrf: str = Form(""),
    next: str = Form("/app"),
    session: AsyncSession = Depends(get_session),
):
    """Check the password, then pick where the user goes next.

    One answer for a wrong email and a wrong password, so the form never says
    which one exists. The account lockout and the per-address limit both apply.
    """
    settings = get_settings()
    _check_form(request, csrf)
    next_path = _safe_next(next)
    # Ten tries per 15 minutes per source address.
    if not limits.allow_ip("signin", client_address(request)):
        return form_page(
            request, "auth/signin.html",
            {"settings": settings, "error": "Too many attempts. Try again in 15 minutes.", "next": next_path},
            status_code=429,
        )

    user = await orgs.user_by_email(session, email)
    # Never say whether the email exists.
    generic = "Email or password is not correct."
    if user is None or not await passwords.verify_password_async(user.password_hash, password):
        if user is not None:
            passwords.register_failure(user, settings.login_max_failures, settings.login_lock_minutes)
        await events.log_account(
            session, type=events.SIGNIN_FAILED, user=user,
            source_address=client_address(request), secret=settings.session_secret,
        )
        await session.commit()
        return form_page(
            request, "auth/signin.html", {"settings": settings, "error": generic, "next": next_path},
            status_code=400,
        )
    if passwords.is_locked(user):
        return form_page(
            request, "auth/signin.html",
            {"settings": settings, "error": "This account is locked for a few minutes.", "next": next_path},
            status_code=423,
        )

    passwords.register_success(user)
    await session.commit()

    # The operator console has its own destination and its own rules.
    if user.is_operator and not user.is_demo and not user.totp_demo_exempt:
        return _used_token(await _finish_signin(session, request, user, None, "ops"))

    # A person can belong to several organisations; the choice page only
    # appears when more than one of them is open.
    memberships = await orgs.memberships_of(session, user.id)
    if not memberships:
        return form_page(
            request, "auth/signin.html",
            {"settings": settings, "error": "This account has no organisation yet.", "next": next_path},
            status_code=400,
        )

    # A shop that the owner closed takes no new session. The owner reaches the
    # closed page through the session that is already open, and reopens it there.
    rows = (
        await session.execute(
            select(Organisation.id, Organisation.status, Organisation.is_demo).where(
                Organisation.id.in_([m.organisation_id for m in memberships])
            )
        )
    ).all()
    # An exempt (demo/operator) account may only enter demo
    # organisations; a real organisation needs a separate real
    # account with mandatory TOTP.
    exempt = orgs.is_exempt_account(user)
    open_ids = {
        org_id for org_id, status, is_demo in rows
        if status != "closed" and (is_demo or not exempt)
    }
    open_memberships = [m for m in memberships if m.organisation_id in open_ids]
    if exempt and memberships and not open_memberships and any(
        status != "closed" for _id, status, _demo in rows
    ):
        return form_page(
            request, "auth/signin.html",
            {"settings": settings,
             "error": "Demo and operator accounts cannot enter a real organisation. "
                      "Use a separate real account with two-factor authentication.",
             "next": next_path},
            status_code=403,
        )
    if not open_memberships:
        return form_page(
            request, "auth/signin.html",
            {"settings": settings,
             "error": "This shop is closed. Ask the owner or the operator to reopen it.",
             "next": next_path},
            status_code=403,
        )
    if len(open_memberships) == 1:
        return _used_token(await _finish_signin(
            session, request, user, open_memberships[0].organisation_id, "app",
            next_path=next_path,
        ))

    return _used_token(await _finish_signin(session, request, user, None, "choose"))


@router.get("/signout")
async def signout_page(request: Request):
    """Ask for confirmation before signing out."""
    settings = get_settings()
    data = sessions.load(request, settings.session_secret)
    return templates.TemplateResponse(
        request, "auth/signout.html",
        {"settings": settings, "signed_in": data is not None,
         "csrf": data.csrf if data else ""},
    )


@router.post("/signout")
async def signout_submit(
    request: Request, csrf: str = Form(""),
    session: AsyncSession = Depends(get_session),
):
    """Sign out. The CSRF token stops another site from doing this."""
    data = sessions.load(request, get_settings().session_secret)
    sessions.require_csrf(data, csrf)
    user = await session.get(User, data.user_id)
    if user is not None and data.version == user.session_version:
        # Sign out everywhere: bumping the version kills this cookie
        # and every other live session for the account at once.
        user.session_version += 1
        await session.commit()
    response = RedirectResponse("/signout", status_code=303)
    sessions.clear(response)
    sessions.clear_pending(response)
    return response


async def _pending_user(request: Request, session: AsyncSession):
    """The pending login and its user, or (None, None)."""
    settings = get_settings()
    pending = sessions.load_pending(request, settings.session_secret)
    user = await session.get(User, pending.user_id) if pending else None
    if pending is None or user is None or pending.version != user.session_version:
        return None, None
    if not settings.feature_totp or totp_auth.is_exempt(user):
        # Emergency switch off, or an exempt account (operator or
        # seeded demo): the code and setup steps are skipped, so this
        # pending value is spent. Sign in with the password.
        return None, None
    return pending, user


async def _complete_pending(session: AsyncSession, request: Request, pending, user):
    """Issue the session a finished code or setup step has earned.

    This is the one place a session may follow a pending login, and
    it goes exactly where the password step aimed.
    """
    if pending.destination == "ops" and (user.is_demo or user.totp_demo_exempt):
        raise HTTPException(status_code=403, detail="operator only")
    if pending.destination == "app" and pending.organisation_id \
            and orgs.is_exempt_account(user):
        organisation = await session.get(Organisation, pending.organisation_id)
        if organisation is not None and not organisation.is_demo:
            raise HTTPException(
                status_code=403,
                detail="Demo and operator accounts cannot enter a real organisation.",
            )
    if pending.destination == "ops":
        await audit.write_platform(
            session, actor_user_id=user.id, action="ops.signin", target="Operator console"
        )
        await session.commit()
    target = pending.next_path if (
        pending.destination == "app" and pending.next_path
    ) else {"app": "/app", "ops": "/ops", "choose": "/signin/choose"}[pending.destination]
    response = RedirectResponse(target, status_code=303)
    sessions.clear_pending(response)
    # The pending login only survives the TOTP code or first-time setup
    # step, so this session was earned with a full second factor.
    _issue_session(request, response, user, pending.organisation_id, amr="totp")
    return _used_token(response)


@router.get("/signin/totp")
async def totp_form(request: Request, session: AsyncSession = Depends(get_session)):
    """Show the code form after a correct password."""
    settings = get_settings()
    pending, user = await _pending_user(request, session)
    if pending is None:
        return RedirectResponse("/signin", status_code=303)
    if pending.stage == "setup":
        return RedirectResponse("/signin/totp/setup", status_code=303)
    if pending.stage != "code" or not user.totp_enabled:
        return RedirectResponse("/signin", status_code=303)
    return form_page(
        request, "auth/totp.html", {"settings": settings, "error": None}
    )


@router.post("/signin/totp")
async def totp_submit(
    request: Request, code: str = Form(""), csrf: str = Form(""),
    session: AsyncSession = Depends(get_session),
):
    """Check a 6-digit code or one recovery code, then finish sign-in."""
    settings = get_settings()
    _check_form(request, csrf)
    if not limits.allow_ip("signin", client_address(request)):
        return form_page(
            request, "auth/totp.html",
            {"settings": settings, "error": "Too many attempts. Try again in 15 minutes."},
            status_code=429,
        )
    pending, user = await _pending_user(request, session)
    if pending is None or pending.stage != "code" or not user.totp_enabled:
        return RedirectResponse("/signin", status_code=303)
    if totp_auth.is_locked(user):
        return form_page(
            request, "auth/totp.html",
            {"settings": settings,
             "error": "Too many wrong codes. Wait a few minutes and sign in again."},
            status_code=423,
        )
    if not await totp_auth.check_code(session, user, code, settings):
        await events.log_account(
            session, type=events.TOTP_FAILED, user=user,
            source_address=client_address(request), secret=settings.session_secret,
            organisation_id=pending.organisation_id,
        )
        await session.commit()
        return form_page(
            request, "auth/totp.html",
            {"settings": settings, "error": "That code is not correct."},
            status_code=400,
        )
    await session.commit()
    return await _complete_pending(session, request, pending, user)


# ------------------------------------------------- forced first setup
# A real organisation account that has not enrolled yet lands here
# after its password, at registration, sign-in and invitation
# acceptance alike. The operator and seeded demo accounts are exempt
# and never land here. No session exists until the QR code is scanned, a
# code confirms the app, and the recovery codes have been shown and
# continued past. Abandoning setup changes nothing: the next password
# sign-in lands here again.


def _setup_page(request, user, *, secret=None, recovery_codes=None, error=None,
                status_code=200):
    # Render the forced first-time setup page: QR, manual key, code field
    # and later the recovery codes.
    settings = get_settings()
    qr = secret_text = None
    if secret is not None:
        uri = totp_security.provisioning_uri(secret, account=user.email)
        qr = segno.make(uri, error="m").svg_data_uri(scale=6, border=2)
        grouped = totp_security.secret_base32(secret)
        secret_text = " ".join(grouped[i:i + 4] for i in range(0, len(grouped), 4))
    response = form_page(
        request, "auth/totp_setup.html",
        {"settings": settings, "user": user, "error": error, "qr": qr,
         "secret_text": secret_text, "recovery_codes": recovery_codes},
        status_code=status_code,
    )
    # The QR, secret key and recovery codes must never be cached.
    response.headers["Cache-Control"] = "no-store"
    return response


def _refresh_setup_pending(response, pending, user):
    """Keep the setup window open while the page is being used."""
    settings = get_settings()
    sessions.issue_pending(
        response, user_id=user.id, organisation_id=pending.organisation_id,
        destination=pending.destination, version=user.session_version,
        secret=settings.session_secret, secure=settings.is_prod,
        stage=pending.stage, next_path=pending.next_path,
    )
    return response


@router.get("/signin/totp/setup")
async def totp_setup_form(request: Request, session: AsyncSession = Depends(get_session)):
    """Step 1 of forced setup: show the QR code for the new secret."""
    pending, user = await _pending_user(request, session)
    if pending is None:
        return RedirectResponse("/signin", status_code=303)
    if pending.stage == "code":
        return RedirectResponse("/signin/totp", status_code=303)
    if pending.stage == "setup_done":
        # Recovery codes were already shown once; they are not shown
        # again. Continue, or sign in with the new app code.
        return _refresh_setup_pending(
            _setup_page(request, user, recovery_codes=[]), pending, user
        )
    if user.totp_enabled or user.totp_exempt:
        return RedirectResponse("/signin", status_code=303)
    secret = totp_auth.pending_secret(user, get_settings())
    if secret is None:
        secret = await totp_auth.start_pending(session, user, get_settings())
        await session.commit()
    return _refresh_setup_pending(
        _setup_page(request, user, secret=secret), pending, user
    )


@router.post("/signin/totp/setup/confirm")
async def totp_setup_confirm(
    request: Request, code: str = Form(""), csrf: str = Form(""),
    session: AsyncSession = Depends(get_session),
):
    """Step 2 of forced setup: prove the app works with a code."""
    settings = get_settings()
    _check_form(request, csrf)
    if not limits.allow_ip("signin", client_address(request)):
        pending, user = await _pending_user(request, session)
        if pending is None or pending.stage != "setup":
            return RedirectResponse("/signin", status_code=303)
        return _setup_page(
            request, user, secret=totp_auth.pending_secret(user, settings),
            error="Too many attempts. Try again in 15 minutes.", status_code=429,
        )
    pending, user = await _pending_user(request, session)
    if pending is None or pending.stage != "setup" or user.totp_enabled:
        return RedirectResponse("/signin", status_code=303)
    try:
        codes = await totp_auth.confirm_pending(session, user, code, settings)
    except totp_auth.EnrolmentError as exc:
        if "not correct" in str(exc).lower():
            # A wrong code at first-time setup is an account security event too.
            await events.log_account(
                session, type=events.TOTP_FAILED, user=user,
                source_address=client_address(request), secret=settings.session_secret,
                organisation_id=pending.organisation_id,
            )
        await session.commit()
        locked = totp_auth.is_locked(user)
        return _refresh_setup_pending(
            _setup_page(
                request, user,
                secret=totp_auth.pending_secret(user, settings),
                error=str(exc), status_code=423 if locked else 400,
            ),
            pending, user,
        )
    await audit.write_platform(
        session, actor_user_id=user.id, action="user.totp_enabled", target="Account security"
    )
    await session.commit()
    # Enrolled, but no session yet: the recovery codes come first.
    # confirm_pending bumped session_version, so the pending value is
    # reissued at the new version in the setup_done stage; every older
    # session cookie for this account is dead.
    response = _setup_page(request, user, recovery_codes=codes)
    sessions.clear(response)
    sessions.issue_pending(
        response, user_id=user.id, organisation_id=pending.organisation_id,
        destination=pending.destination, version=user.session_version,
        secret=settings.session_secret, secure=settings.is_prod,
        stage="setup_done", next_path=pending.next_path,
    )
    # Do NOT call _used_token() here: _setup_page() has just issued a
    # fresh one-use form CSRF cookie for the recovery-codes page. Deleting
    # the form cookie after setting it made a real browser drop the new
    # token (cookies apply in wire order), so the very next click on
    # "I saved them, continue" failed with "That form has expired". The
    # old token is already replaced by the fresh cookie.
    return response


@router.post("/signin/totp/setup/continue")
async def totp_setup_continue(
    request: Request, csrf: str = Form(""),
    session: AsyncSession = Depends(get_session),
):
    """Step 3 of forced setup: the user saved the recovery codes, open the session."""
    _check_form(request, csrf)
    if not limits.allow_ip("signin", client_address(request)):
        return RedirectResponse("/signin", status_code=303)
    pending, user = await _pending_user(request, session)
    if pending is None or pending.stage != "setup_done" or not user.totp_enabled:
        return RedirectResponse("/signin", status_code=303)
    return await _complete_pending(session, request, pending, user)


@router.get("/signin/choose")
async def choose_form(
    request: Request, user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """Organisation picker for a user who belongs to more than one shop."""
    data = sessions.load(request, get_settings().session_secret)
    if user is None or data is None or not totp_auth.session_allowed(user, get_settings()):
        return RedirectResponse("/signin", status_code=303)
    memberships = await orgs.memberships_of(session, user.id)
    names = {}
    organisations = {}
    if memberships:
        rows = (
            await session.execute(
                select(Organisation).where(
                    Organisation.id.in_([m.organisation_id for m in memberships])
                )
            )
        ).scalars()
        organisations = {o.id: o for o in rows}
        names = {o.id: o.name for o in organisations.values()}
    # Exempt demo/operator accounts are offered demo organisations
    # only; a real organisation is not theirs to choose.
    if orgs.is_exempt_account(user):
        memberships = [
            m for m in memberships
            if organisations.get(m.organisation_id) is not None
            and organisations[m.organisation_id].is_demo
        ]
    if not memberships:
        if orgs.is_exempt_account(user):
            raise HTTPException(
                status_code=403,
                detail="Demo and operator accounts cannot enter a real organisation.",
            )
        return RedirectResponse("/signin", status_code=303)
    if len(memberships) == 1:
        organisation = await session.get(Organisation, memberships[0].organisation_id)
        if organisation is None or organisation.status == "closed":
            return RedirectResponse("/signin", status_code=303)
        response = RedirectResponse("/app", status_code=303)
        _issue_session(
            request, response, user, memberships[0].organisation_id,
            amr=data.amr if data else "password",
        )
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
    """Open a session for the chosen organisation, if the user is a member."""
    data = sessions.load(request, get_settings().session_secret)
    if data is None:
        return RedirectResponse("/signin", status_code=303)
    sessions.require_csrf(data, csrf)
    user = await session.get(User, data.user_id)
    if user is not None and (data.version != user.session_version
                             or not totp_auth.session_allowed(user, get_settings())):
        user = None
    memberships = await orgs.memberships_of(session, user.id) if user else []
    if organisation_id not in {m.organisation_id for m in memberships}:
        return RedirectResponse("/signin", status_code=303)
    organisation = await session.get(Organisation, organisation_id)
    if organisation is None or organisation.status == "closed":
        return RedirectResponse("/signin", status_code=303)
    if not organisation.is_demo and orgs.is_exempt_account(user):
        raise HTTPException(
            status_code=403,
            detail="Demo and operator accounts cannot enter a real organisation.",
        )
    response = RedirectResponse("/app", status_code=303)
    _issue_session(request, response, user, organisation_id, amr=data.amr)
    return response


@router.get("/invite/{raw_token}")
async def invite_form(request: Request, raw_token: str, session: AsyncSession = Depends(get_session)):
    """Show the invitation page, or why the link cannot be used."""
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
    refusal = await orgs.invitation_refusal(session, invitation, existing)
    if refusal is not None:
        return form_page(
            request, "auth/invite.html",
            {"settings": settings, "invitation": None, "token": raw_token,
             "error": refusal},
            status_code=404,
        )
    organisation_name = await _invitation_org_name(session, invitation)
    return form_page(
        request, "auth/invite.html",
        {"settings": settings, "invitation": invitation, "error": None, "token": raw_token,
         "organisation_name": organisation_name, "existing_user": existing},
    )


@router.post("/invite/{raw_token}")
async def invite_accept(
    request: Request, raw_token: str, password: str = Form(""), csrf: str = Form(""),
    session: AsyncSession = Depends(get_session),
):
    """Accept an invitation: create the account if it is new, or check the
    existing account's password, then add the membership. TOTP still follows."""
    settings = get_settings()
    _check_form(request, csrf)
    if not limits.allow_ip("invite_accept", client_address(request)):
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
    # State around the link (organisation, inviter, exempt or
    # already-member account) is checked before a new account is
    # created, and a refused link is burned so it cannot be replayed
    # when the state changes.
    refusal = await orgs.invitation_refusal(session, invitation, user)
    if refusal is not None:
        if await orgs.burn_invitation(session, invitation):
            await session.commit()
        else:
            await session.commit()  # no-op update; keeps loaded objects usable
        return form_page(
            request, "auth/invite.html",
            {"settings": settings, "invitation": None, "token": raw_token,
             "error": refusal},
            status_code=400,
        )
    organisation_name = await _invitation_org_name(session, invitation)
    if user is None:
        problem = passwords.check_strength(password)
        if problem:
            return form_page(
                request, "auth/invite.html",
                {"settings": settings, "invitation": invitation, "token": raw_token,
                 "organisation_name": organisation_name,
                 "error": problem, "existing_user": None},
                status_code=400,
            )
        invite_email = orgs.normalise_email(invitation.email)
        user = User(id=new_id(), email=invite_email,
                    password_hash=await passwords.hash_password_async(password))
        session.add(user)
        try:
            await session.commit()
        except IntegrityError:
            # Another request registered this email first (case and
            # whitespace are the same address). Never make a second
            # account for one email address.
            await session.rollback()
            return form_page(
                request, "auth/invite.html",
                {"settings": settings,
                 "invitation": await orgs.invitation_by_token(session, raw_token),
                 "token": raw_token,
                 "organisation_name": organisation_name,
                 "error": "This email is already registered. Sign in instead.",
                 "existing_user": await orgs.user_by_email(session, invite_email)},
                status_code=400,
            )
    elif not await passwords.verify_password_async(user.password_hash, password or ""):
        # an existing account must prove it owns the address
        return form_page(
            request, "auth/invite.html",
            {"settings": settings, "invitation": invitation, "token": raw_token,
             "organisation_name": organisation_name,
             "error": "Enter the password of the existing account.", "existing_user": user},
            status_code=400,
        )

    try:
        membership = await orgs.accept_invite(session, invitation=invitation, user=user)
    except orgs.InviteError as exc:
        return form_page(
            request, "auth/invite.html",
            {"settings": settings, "invitation": invitation, "token": raw_token,
             "organisation_name": organisation_name,
             "error": str(exc), "existing_user": user},
            status_code=400,
        )
    # Mandatory TOTP still applies: an enrolled account owes its
    # code and a new or unenrolled account owes first-time setup.
    # The invitation is accepted and the membership exists, but no
    # session is issued until the code or setup step finishes, so
    # the dashboard cannot be reached with the password alone.
    return _used_token(await _finish_signin(
        session, request, user, membership.organisation_id, "app"
    ))
