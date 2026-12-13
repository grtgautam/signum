"""Test fixtures.

The environment is set before the application is imported, so the app talks to
the test database and never to the development one.
"""

import base64
import os
import re

os.environ["DATABASE_URL"] = "postgresql+asyncpg://qr:qr@127.0.0.1:55432/qrpay_test"
os.environ["APP_BASE_URL"] = "http://localhost:8000"
os.environ["SESSION_SECRET"] = "test-session-secret-that-is-long-enough-32"
os.environ["PLATFORM_KEK"] = base64.b64encode(b"test-kek-32-bytes-long-abcdefghi").decode()
os.environ["ENV"] = "dev"

import httpx  # noqa: E402
import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.db import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Base  # noqa: E402
from app.security import limits  # noqa: E402
from app.services import orgs  # noqa: E402
from app.settings import get_settings  # noqa: E402

BASE = "http://localhost:8000"
PASSWORD = "correct horse battery staple"


def csrf(html: str) -> str:
    match = re.search(r'name="csrf" value="([^"]+)"', html)
    assert match, "no csrf token in page"
    return match.group(1)


@pytest_asyncio.fixture(scope="session", autouse=True)
async def schema():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    yield
    await engine.dispose()


@pytest_asyncio.fixture(autouse=True)
async def clean(schema):
    limits.reset()
    yield
    async with engine.begin() as conn:
        tables = ", ".join(f'"{name}"' for name in Base.metadata.tables)
        await conn.execute(text(f"TRUNCATE {tables} CASCADE"))


@pytest_asyncio.fixture
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url=BASE) as c:
        yield c


@pytest_asyncio.fixture
async def db():
    async with SessionLocal() as session:
        yield session


async def make_org(email="owner@example.test", org_name="Evertas, UAB",
                   location_name="Parking, Kaunas", password=PASSWORD):
    async with SessionLocal() as session:
        user, org = await orgs.register(
            session, org_name=org_name, email=email, password=password,
            location_name=location_name, settings=get_settings(),
        )
        return {"user_id": user.id, "org_id": org.id, "email": email, "password": password}


async def form_csrf(client: httpx.AsyncClient, path: str) -> str:
    """A page that nobody signed in for carries its own one-use token."""
    page = await client.get(path)
    return csrf(page.text)


async def signin_attempt(client: httpx.AsyncClient, email, password, **kwargs):
    token = await form_csrf(client, "/signin")
    return await client.post(
        "/signin", data={"email": email, "password": password, "csrf": token}, **kwargs
    )


async def signin(client: httpx.AsyncClient, email="owner@example.test", password=PASSWORD):
    response = await signin_attempt(client, email, password, follow_redirects=False)
    assert response.status_code == 303, response.text
    return response


async def signout(client: httpx.AsyncClient):
    token = await form_csrf(client, "/signout")
    return await client.post("/signout", data={"csrf": token}, follow_redirects=False)


async def register(client: httpx.AsyncClient, **data):
    token = await form_csrf(client, "/register")
    return await client.post("/register", data={**data, "csrf": token}, follow_redirects=False)


async def accept_invite(client: httpx.AsyncClient, link: str, password=PASSWORD):
    token = await form_csrf(client, f"/invite/{link}")
    return await client.post(
        f"/invite/{link}", data={"password": password, "csrf": token},
        follow_redirects=False,
    )


async def enrol_kiosk(client: httpx.AsyncClient, location_id: str, name="Kiosk 2"):
    page = await client.get("/app/locations")
    token = csrf(page.text)
    response = await client.post(
        f"/app/locations/{location_id}/kiosks/new", data={"name": name, "csrf": token}
    )
    assert response.status_code == 200, response.text
    kiosk_id = re.search(r"<code>([A-Z0-9]{12})</code>", response.text).group(1)
    secret = re.search(r"<code>(ksk_[^<]+)</code>", response.text).group(1)
    return kiosk_id, secret


def kiosk_headers(kiosk_id: str, secret: str) -> dict:
    return {"Authorization": f"Kiosk {kiosk_id}:{secret}"}


async def issue_code(client: httpx.AsyncClient, kiosk_id: str, secret: str,
                     amount_minor=500, description="Parking, 1 hour"):
    response = await client.post(
        "/kiosk/api/codes",
        json={"amount_minor": amount_minor, "currency": "EUR", "description": description},
        headers=kiosk_headers(kiosk_id, secret),
    )
    assert response.status_code == 200, response.text
    return response.json()


async def first_location(client: httpx.AsyncClient) -> str:
    page = await client.get("/app/locations")
    return re.search(r"/app/locations/([A-Z0-9]{12})", page.text).group(1)
