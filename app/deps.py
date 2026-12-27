"""Request dependencies: the session, the user and the tenant context."""

from fastapi import Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from . import access
from .access import Ctx
from .db import get_session
from .models import User
from .security import sessions
from .services import totp_auth
from .settings import Settings, get_settings

def settings_dep() -> Settings:
    # FastAPI dependency that returns the settings.
    return get_settings()


async def get_session_data(request: Request) -> sessions.Session | None:
    # Read the signed session cookie from this request.
    return sessions.load(request, get_settings().session_secret)


async def current_user(
    request: Request,
    session: AsyncSession = Depends(get_session),
    data: sessions.Session | None = Depends(get_session_data),
) -> User | None:
    # Resolve the signed-in user; reject a cookie whose session version changed.
    if data is None:
        return None
    user = await session.get(User, data.user_id)
    if user is not None and data.version != user.session_version:
        # Signed out, password changed or 2FA changed since this cookie
        # was issued. The cookie is dead even though it has not expired.
        user = None
    request.state.user = user
    request.state.session_data = data
    return user


async def require_user(user: User | None = Depends(current_user)) -> User:
    # 401 unless a valid user is signed in and the TOTP rules pass.
    if user is None:
        raise HTTPException(status_code=401, detail="sign in")
    if not totp_auth.session_allowed(user, get_settings()):
        # A real account that has not enrolled in mandatory TOTP yet.
        # An old session cookie must not open the dashboard, the
        # operator console or the account pages: sign in again and
        # finish the forced setup first. Seeded demo accounts and
        # the operator are exempt and pass here.
        raise HTTPException(status_code=401, detail="sign in")
    return user


async def dashboard_ctx(
    request: Request,
    user: User = Depends(require_user),
    session: AsyncSession = Depends(get_session),
    data: sessions.Session | None = Depends(get_session_data),
) -> Ctx:
    """The only way a dashboard route obtains its organisation. Never from the URL."""
    ctx = await access.resolve(session, user, data.organisation_id if data else None)
    # Demo default-deny for dashboard mutations (allowlist in access.py).
    access.require_demo_mutation_allowed(ctx, request.method, request.url.path)
    request.state.ctx = ctx
    return ctx


async def operator_user(user: User = Depends(require_user)) -> User:
    # A demo account is never an operator, even if the flag was set
    # on it by an old seed: the public demo password must not open /ops.
    if not user.is_operator or user.is_demo or user.totp_demo_exempt:
        raise HTTPException(status_code=403, detail="operator only")
    return user
