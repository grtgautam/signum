"""Engine, session factory and the FastAPI dependency."""

from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from .settings import get_settings

_settings = get_settings()

# Small pool and a short recycle: a free instance has 512 MB, and a managed
# database that scales to zero drops idle connections.
engine = create_async_engine(
    _settings.database_url,
    pool_pre_ping=True,
    pool_size=3,
    max_overflow=2,
    pool_recycle=280,
    future=True,
)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


async def get_session() -> AsyncIterator[AsyncSession]:
    # One database session per request, closed when the request ends.
    async with SessionLocal() as session:
        yield session
