"""Change your own password (SEC-05).

Any signed-in person may change their own password: an owner, a manager, a
viewer or an operator. The form asks for the current password, so a stolen
session cookie is not enough on its own. There is no reset by email, because
this installation has no mail server.

The form carries the per-render token that the pages without a session use:
the token is random, it is kept in a signed cookie of its own, it is repeated
in the form, and it is dropped when the change succeeds.
"""

from fastapi import APIRouter, Depends, Form, Request
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_session
from ..deps import require_user
from ..models import User
from ..security import passwords, sessions
from ..security.sessions import CsrfError
from ..settings import get_settings
from ..templating import form_page

router = APIRouter()


def _check_form(request: Request, form_token: str | None) -> None:
    if not sessions.check_form(
        get_settings().session_secret, request.cookies.get(sessions.FORM_COOKIE), form_token
    ):
        raise CsrfError("CSRF token missing or wrong")


def _page(request: Request, user: User, *, error: str | None = None, done: bool = False,
          status_code: int = 200):
    return form_page(
        request, "account/password.html",
        {"settings": get_settings(), "user": user, "error": error, "done": done},
        status_code=status_code,
    )


@router.get("/app/me/password")
async def password_form(request: Request, user: User = Depends(require_user)):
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
    _check_form(request, csrf)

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
    await session.commit()
    # The session cookie is left alone, so the person stays signed in here.
    return _page(request, user, done=True)
