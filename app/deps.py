"""Request dependencies: the session, the user and the tenant context."""

from fastapi import Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from . import access
from .access import Ctx
from .db import get_session
from .models import User
from .security import sessions
from .settings import Settings, get_settings

def settings_dep() -> Settings:
    return get_settings()


async def get_session_data(request: Request) -> sessions.Session | None:
    return sessions.load(request, get_settings().session_secret)


async def current_user(
    request: Request,
    session: AsyncSession = Depends(get_session),
    data: sessions.Session | None = Depends(get_session_data),
) -> User | None:
    if data is None:
        return None
    user = await session.get(User, data.user_id)
    request.state.user = user
    request.state.session_data = data
    return user


async def require_user(user: User | None = Depends(current_user)) -> User:
    if user is None:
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
    request.state.ctx = ctx
    return ctx


async def operator_user(user: User = Depends(require_user)) -> User:
    if not user.is_operator:
        raise HTTPException(status_code=403, detail="operator only")
    return user
