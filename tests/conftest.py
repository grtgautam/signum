"""Test fixtures.

The environment is set before the application is imported, so the app talks to
the test database and never to the development one.
"""

import base64
import os
import re

# A separate database can be named so parallel work never shares tables.
os.environ["DATABASE_URL"] = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+asyncpg://qr:qr@127.0.0.1:55432/qrpay_test"
)
# The schema fixture drops every table, so refuse anything that does
# not look like a test database before the app is even imported.
_db_name = os.environ["DATABASE_URL"].split("?")[0].rsplit("/", 1)[-1]
assert "test" in _db_name, f"refusing to run tests against {_db_name!r}"
os.environ["APP_BASE_URL"] = "http://localhost:8000"
os.environ["SESSION_SECRET"] = "test-session-secret-that-is-long-enough-32"
os.environ["PLATFORM_KEK"] = base64.b64encode(b"test-kek-32-bytes-long-abcdefghi").decode()
os.environ["ENV"] = "dev"

import httpx  # noqa: E402
import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.db import SessionLocal, engine  # noqa: E402
from app.ids import new_id  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Base, RecoveryCode  # noqa: E402
from app.security import limits  # noqa: E402
from app.security import totp as totp_security  # noqa: E402
from app.services import orgs  # noqa: E402
from app.settings import get_settings  # noqa: E402

BASE = "http://localhost:8000"
PASSWORD = "Correct-Horse-Battery-9!"

# Mandatory TOTP: the helpers below complete the real second step --
# forced setup for a new account, a recovery code for an enrolled one
# -- instead of bypassing it. make_org enrols its owner with this
# secret and a stock of recovery codes, so signin() can finish the
# code step as often as a test needs without replaying a TOTP code.
TEST_TOTP_SECRET = b"12345678901234567890"
_totp_by_email: dict[str, dict] = {}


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
    _totp_by_email.clear()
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
                   location_name="Parking, Kaunas", password=PASSWORD, totp=True):
    """An organisation whose owner is already enrolled in mandatory TOTP.

    totp=False leaves the owner unenrolled, for forced-setup tests.
    """
    from datetime import datetime, timezone

    async with SessionLocal() as session:
        user, org = await orgs.register(
            session, org_name=org_name, email=email, password=password,
            location_name=location_name, settings=get_settings(),
        )
        if totp:
            user.totp_secret_enc = totp_security.encrypt_secret(
                TEST_TOTP_SECRET, get_settings().kek,
                user_id=user.id, purpose="active",
            )
            user.totp_enabled_at = datetime.now(timezone.utc)
            recovery = totp_security.new_recovery_codes(24)
            for value in recovery:
                session.add(RecoveryCode(
                    id=new_id(), user_id=user.id,
                    code_hash=totp_security.recovery_hash(value),
                ))
            await session.commit()
            _totp_by_email[email] = {"secret": TEST_TOTP_SECRET, "recovery": recovery}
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



def _remember_totp(email, secret, recovery):
    if email:
        _totp_by_email[email] = {"secret": secret, "recovery": list(recovery)}


async def complete_totp(client: httpx.AsyncClient, response, email=None):
    """Finish a mandatory TOTP code or forced-setup step for real.

    Returns the final response (a redirect to the console, /ops or
    organisation choice). A response that is not a TOTP step is
    returned unchanged, so demo-exempt and operator sign-ins, which
    are password only, pass through.
    """
    for _ in range(4):
        if response.status_code == 200 and "/signin/totp/setup" in response.text:
            # Registration wizard kiosk-secret page: setup is next.
            location = "/signin/totp/setup"
        elif response.status_code != 303:
            return response
        else:
            location = response.headers.get("location", "")
        if location == "/signin/totp":
            known = _totp_by_email.get(email or "", {})
            recovery = known.get("recovery") or []
            if recovery:
                value = recovery.pop(0)
            elif known.get("secret"):
                value = totp_security.code_for_step(
                    known["secret"], totp_security.current_step()
                )
            else:
                raise AssertionError(f"no TOTP code known for {email!r}")
            token = await form_csrf(client, "/signin/totp")
            response = await client.post(
                "/signin/totp", data={"code": value, "csrf": token},
                follow_redirects=False,
            )
            assert response.status_code == 303, response.text
        elif location == "/signin/totp/setup":
            page = await client.get("/signin/totp/setup")
            assert page.status_code == 200, page.text
            secret_text = re.search(r"<code>([A-Z2-7 ]+)</code>", page.text).group(1)
            raw = secret_text.replace(" ", "")
            secret = base64.b32decode(raw + "=" * (-len(raw) % 8))
            value = totp_security.code_for_step(secret, totp_security.current_step())
            confirmed = await client.post(
                "/signin/totp/setup/confirm",
                data={"code": value, "csrf": csrf(page.text)},
                follow_redirects=False,
            )
            assert confirmed.status_code == 200, confirmed.text
            recovery = re.findall(
                r"<code>([A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4})</code>", confirmed.text
            )
            assert len(recovery) == 8, confirmed.text
            found = re.search(r"set up for ([^< ]+@[^< ]+)", confirmed.text)
            _remember_totp(email or (found.group(1) if found else None), secret, recovery)
            response = await client.post(
                "/signin/totp/setup/continue",
                data={"csrf": csrf(confirmed.text)}, follow_redirects=False,
            )
            assert response.status_code == 303, response.text
        else:
            return response
    raise AssertionError("TOTP step did not finish")


async def signin(client: httpx.AsyncClient, email="owner@example.test", password=PASSWORD):
    """Password plus the mandatory TOTP step, ending signed in."""
    response = await signin_attempt(client, email, password, follow_redirects=False)
    assert response.status_code == 303, response.text
    return await complete_totp(client, response, email)


async def signout(client: httpx.AsyncClient):
    page = await client.get("/signout")
    match = re.search(r'name="csrf" value="([^"]+)"', page.text)
    if not match:
        # Only a pending TOTP step, no session: dropping the cookies
        # is the sign-out.
        client.cookies.clear()
        return page
    return await client.post(
        "/signout", data={"csrf": match.group(1)}, follow_redirects=False
    )


async def register_attempt(client: httpx.AsyncClient, **data):
    """Registration password step only; no TOTP setup completed."""
    token = await form_csrf(client, "/register")
    # The terms checkbox is mandatory; a test can override it with agree_terms="".
    payload = {"agree_terms": "1", **data, "csrf": token}
    return await client.post("/register", data=payload, follow_redirects=False)


async def register(client: httpx.AsyncClient, **data):
    """Register and complete the forced TOTP setup, ending signed in."""
    response = await register_attempt(client, **data)
    if response.status_code in (200, 303):
        response = await complete_totp(client, response, data.get("email"))
    return response


async def accept_invite_attempt(client: httpx.AsyncClient, link: str, password=PASSWORD):
    """Invitation password step only; no TOTP step completed."""
    token = await form_csrf(client, f"/invite/{link}")
    return await client.post(
        f"/invite/{link}", data={"password": password, "csrf": token},
        follow_redirects=False,
    )


async def accept_invite(client: httpx.AsyncClient, link: str, password=PASSWORD,
                        email=None):
    """Accept an invitation and finish its mandatory TOTP step."""
    if email is None:
        page = await client.get(f"/invite/{link}")
        found = re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+", page.text)
        email = found.group(0) if found else None
    response = await accept_invite_attempt(client, link, password)
    if response.status_code == 303:
        response = await complete_totp(client, response, email)
    return response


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
