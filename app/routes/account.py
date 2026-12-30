"""Change your own password and TOTP two-factor setup (SEC-05, SEC-16).

Any signed-in person may change their own password: an owner, a manager, a
viewer or an operator. The form asks for the current password, so a stolen
session cookie is not enough on its own. There is no reset by email, because
this installation has no mail server.

The form carries the per-render token that the pages without a session use:
the token is random, it is kept in a signed cookie of its own, it is repeated
in the form, and it is dropped when the change succeeds.
"""

import segno
from fastapi import APIRouter, Depends, Form, Request
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_session
from ..deps import require_user
from ..ids import new_id
from ..ids import token as _token
from ..models import RecoveryCode, User
from ..security import passwords, sessions
from ..security import totp as totp_security
from ..security.sessions import CsrfError
from ..services import audit, totp_auth
from ..settings import get_settings
from ..templating import form_page

router = APIRouter()


def _check_form(request: Request, form_token: str | None) -> None:
    # Refuse the post unless the hidden field matches the signed form cookie.
    if not sessions.check_form(
        get_settings().session_secret, request.cookies.get(sessions.FORM_COOKIE), form_token
    ):
        raise CsrfError("CSRF token missing or wrong")


def _page(request: Request, user: User, *, error: str | None = None, done: bool = False,
          status_code: int = 200):
    # Render the password page with a fresh form token.
    return form_page(
        request, "account/password.html",
        {"settings": get_settings(), "user": user, "error": error, "done": done},
        status_code=status_code,
    )


@router.get("/app/me/password")
async def password_form(request: Request, user: User = Depends(require_user)):
    """Show the change-password form for the signed-in user."""
    return _page(request, user)


@router.post("/app/me/password")
async def password_submit(
    request: Request,
    current: str = Form(""),
    new: str = Form(""),
    again: str = Form(""),
    csrf: str = Form(""),
    user: User = Depends(require_user),
    session: AsyncSession = Depends(get_session),
):
    """Validate the three fields and save the new password."""
    _check_form(request, csrf)
    # The shared demo account has a public password, so it cannot be changed.
    if user.is_demo:
        return _page(request, user, error="Demo account: password change is disabled in the demo sandbox.", status_code=403)

    # The current password is checked before anything else, and a wrong one
    # changes nothing.
    if not await passwords.verify_password_async(user.password_hash, current):
        return _page(
            request, user, error="The current password is not correct.", status_code=400
        )

    problem = passwords.check_strength(new)
    if problem:
        return _page(request, user, error=problem, status_code=400)
    if new != again:
        return _page(
            request, user, error="The two new passwords are not the same.", status_code=400
        )

    user.password_hash = await passwords.hash_password_async(new)
    # Every other session dies at once; this browser is reissued below.
    user.session_version += 1
    await session.commit()
    response = _page(request, user, done=True)
    _reissue(request, response, user)
    return response


# ------------------------------------------------- TOTP two-factor (FR-28)
# Mandatory for every real organisation account at every sign-in.
# The only exemptions, both labelled, are a seeded demo account that
# is not enrolled and the operator, who signs in with password only. There is no turn-off: a lost or replaced phone is handled by
# reset/re-enrol, which needs the password and a current code or
# recovery code, never the password alone, so a stolen session cookie
# or a stolen password cannot replace the authenticator.


def _reissue(request: Request, response, user: User) -> None:
    """Keep this browser signed in after a session-version bump."""
    settings = get_settings()
    data = sessions.load(request, settings.session_secret)
    sessions.issue(
        response, user_id=user.id,
        organisation_id=data.organisation_id if data else None,
        csrf=data.csrf if data else _token(24),
        secret=settings.session_secret, secure=settings.is_prod,
        version=user.session_version,
        amr=data.amr if data else "password",
    )


async def _recovery_left(session: AsyncSession, user: User) -> int:
    # Number of unused recovery codes, shown on the TOTP page.
    return (
        await session.execute(
            select(func.count()).select_from(RecoveryCode).where(
                RecoveryCode.user_id == user.id, RecoveryCode.used_at.is_(None)
            )
        )
    ).scalar_one()


async def _totp_page(request, user, session, *, error=None, qr=None, secret_text=None,
                     recovery_codes=None, done=None, status_code=200,
                     confirm_retry=False):
    # Shared render for every TOTP screen: setup, confirm, done and errors.
    response = form_page(
        request, "account/totp.html",
        {"settings": get_settings(), "user": user, "error": error, "qr": qr,
         "secret_text": secret_text, "recovery_codes": recovery_codes,
         "done": done, "confirm_retry": confirm_retry,
         "recovery_left": await _recovery_left(session, user)},
        status_code=status_code,
    )
    # The QR, secret key and recovery codes must never be cached.
    response.headers["Cache-Control"] = "no-store"
    return response


def _qr(user: User, secret: bytes | None) -> str | None:
    # Build the otpauth:// QR code as a data URL for the page.
    if secret is None:
        return None
    uri = totp_security.provisioning_uri(secret, account=user.email)
    return segno.make(uri, error="m").svg_data_uri(scale=6, border=2)


def _secret_text(secret: bytes | None) -> str | None:
    # Manual-entry key in groups of four, for people who cannot scan the QR.
    if secret is None:
        return None
    grouped = totp_security.secret_base32(secret)
    return " ".join(grouped[i:i + 4] for i in range(0, len(grouped), 4))

@router.get("/app/me/totp")
async def totp_form(request: Request, user: User = Depends(require_user),
                    session: AsyncSession = Depends(get_session)):
    """Show the two-factor status and the start, reset and recovery forms."""
    return await _totp_page(request, user, session)


@router.post("/app/me/totp/start")
async def totp_start(request: Request, password: str = Form(""), csrf: str = Form(""),
                     user: User = Depends(require_user),
                     session: AsyncSession = Depends(get_session)):
    """First-time TOTP setup. Needs the password; shows the QR code once."""
    settings = get_settings()
    if user.is_demo:
        return await _totp_page(request, user, session, status_code=403,
                                error="Demo account: two-factor setup is disabled in the demo sandbox.")
    _check_form(request, csrf)
    if not settings.feature_totp:
        return await _totp_page(request, user, session, status_code=400,
                                error="Two-factor authentication is switched off on this installation.")
    if user.is_operator:
        return await _totp_page(request, user, session, status_code=400,
                                error="Operator exemption: the operator signs in with the password only, so no authenticator setup is needed.")
    if user.totp_enabled:
        return await _totp_page(request, user, session, status_code=400,
                                error="Two-factor authentication is already on. Use reset below to set up a new app; it cannot be turned off.")
    if not await passwords.verify_password_async(user.password_hash, password):
        return await _totp_page(request, user, session, status_code=400,
                                error="The password is not correct.")
    secret = await totp_auth.start_pending(session, user, settings)
    await session.commit()
    return await _totp_page(request, user, session, qr=_qr(user, secret),
                            secret_text=_secret_text(secret))


@router.post("/app/me/totp/confirm")
async def totp_confirm(request: Request, code: str = Form(""), csrf: str = Form(""),
                       user: User = Depends(require_user),
                       session: AsyncSession = Depends(get_session)):
    """Confirm the pending secret with a code. This turns TOTP on and shows recovery codes."""
    _check_form(request, csrf)
    settings = get_settings()
    if user.is_demo:
        return await _totp_page(request, user, session, status_code=403,
                                error="Demo account: two-factor setup is disabled in the demo sandbox.")
    if not settings.feature_totp:
        return await _totp_page(request, user, session, status_code=400,
                                error="This setup has expired. Start again.")
    was_enabled = user.totp_enabled
    try:
        codes = await totp_auth.confirm_pending(session, user, code, settings)
    except totp_auth.EnrolmentError as exc:
        await session.commit()
        # Never re-show the QR code or secret key here: start/reset
        # proved the password (and a current code) before showing
        # them once, but this error page is reachable with a session
        # cookie alone. Re-showing the pending secret would let a
        # stolen session extract it, confirm an attacker's app and
        # replace the authenticator. Offer only a code retry for the
        # app that was already scanned; seeing a QR code again needs
        # start/reset, with the password (and a current code) again.
        return await _totp_page(
            request, user, session,
            status_code=423 if totp_auth.is_locked(user) else 400,
            error=str(exc),
            confirm_retry=totp_auth.pending_secret(user, settings) is not None,
        )
    await audit.write_platform(
        session, actor_user_id=user.id,
        action="user.totp_reset" if was_enabled else "user.totp_enabled",
        target="Account security",
    )
    await session.commit()
    response = await _totp_page(
        request, user, session, recovery_codes=codes,
        done=("Two-factor authentication has been reset to the new app. "
              "The old app and old recovery codes no longer work."
              if was_enabled else "Two-factor authentication is on."),
    )
    _reissue(request, response, user)
    return response


@router.post("/app/me/totp/reset")
async def totp_reset(request: Request, password: str = Form(""), code: str = Form(""),
                       csrf: str = Form(""), user: User = Depends(require_user),
                       session: AsyncSession = Depends(get_session)):
    """Start reset/re-enrol for a new authenticator app.

    Needs the password and a current 6-digit code or one recovery
    code. The password alone never starts a reset, and there is no
    way to turn TOTP off. The old secret and recovery codes keep
    working until the new setup is confirmed, so abandoning the
    reset cannot lock the account.
    """
    _check_form(request, csrf)
    settings = get_settings()
    if user.is_demo:
        return await _totp_page(request, user, session, status_code=403,
                                error="Demo account: two-factor setup is disabled in the demo sandbox.")
    if not settings.feature_totp:
        return await _totp_page(request, user, session, status_code=400,
                                error="Two-factor authentication is switched off on this installation.")
    if not user.totp_enabled:
        return await _totp_page(request, user, session, status_code=400,
                                error="Two-factor authentication is not on.")
    if not await passwords.verify_password_async(user.password_hash, password):
        return await _totp_page(request, user, session, status_code=400,
                                error="The password is not correct.")
    if not await totp_auth.check_code(session, user, code, settings):
        await session.commit()
        return await _totp_page(request, user, session, status_code=400,
                                error="That code is not correct.")
    secret = await totp_auth.start_pending(session, user, settings)
    await session.commit()
    return await _totp_page(request, user, session, qr=_qr(user, secret),
                            secret_text=_secret_text(secret))


@router.post("/app/me/totp/recovery")
async def totp_recovery(request: Request, password: str = Form(""), code: str = Form(""),
                        csrf: str = Form(""), user: User = Depends(require_user),
                        session: AsyncSession = Depends(get_session)):
    """Replace all recovery codes. Needs the password and a current code first."""
    _check_form(request, csrf)
    settings = get_settings()
    if user.is_demo:
        return await _totp_page(request, user, session, status_code=403,
                                error="Demo account: two-factor setup is disabled in the demo sandbox.")
    if not user.totp_enabled:
        return await _totp_page(request, user, session, status_code=400,
                                error="Two-factor authentication is not on.")
    if not await passwords.verify_password_async(user.password_hash, password):
        return await _totp_page(request, user, session, status_code=400,
                                error="The password is not correct.")
    if not await totp_auth.check_code(session, user, code, settings):
        await session.commit()
        return await _totp_page(request, user, session, status_code=400,
                                error="That code is not correct.")
    # Old codes die at once: delete the rows, then store the new hashes.
    codes = totp_security.new_recovery_codes()
    await session.execute(delete(RecoveryCode).where(RecoveryCode.user_id == user.id))
    for recovery in codes:
        session.add(RecoveryCode(
            id=new_id(), user_id=user.id,
            code_hash=totp_security.recovery_hash(recovery),
        ))
    await audit.write_platform(
        session, actor_user_id=user.id,
        action="user.totp_recovery_regenerated", target="Account security",
    )
    await session.commit()
    return await _totp_page(request, user, session, recovery_codes=codes,
                            done="New recovery codes. The old codes no longer work.")
