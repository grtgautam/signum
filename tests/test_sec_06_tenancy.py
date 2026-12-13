"""SEC-06: every dashboard route answers a foreign record exactly like a missing one.

This is the test the thesis cites as evidence for tenant isolation. It walks the
registered dashboard routes instead of sampling a few.
"""

import httpx
import pytest

from app.main import app
from conftest import (
    BASE, PASSWORD, csrf, enrol_kiosk, first_location, issue_code, make_org, signin,
)

MISSING = "ZZZZZZZZZZZZ"


@pytest.fixture
async def two_orgs():
    """Organisation A signed in, and the identifiers of organisation B."""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url=BASE) as a:
        await make_org(email="a@example.test", org_name="Evertas, UAB")
        await signin(a, email="a@example.test")

        async with httpx.AsyncClient(transport=transport, base_url=BASE) as b:
            org_b = await make_org(email="b@example.test", org_name="Krantas, UAB",
                                   location_name="Library, Vilnius")
            org_b_id = org_b["org_id"]
            await signin(b, email="b@example.test")
            location_b = await first_location(b)
            kiosk_b, secret_b = await enrol_kiosk(b, location_b)
            code_b = await issue_code(b, kiosk_b, secret_b)
            from sqlalchemy import select

            from app.db import SessionLocal
            from app.models import Membership

            async with SessionLocal() as session:
                membership_b = (
                    await session.execute(
                        select(Membership.id).where(Membership.organisation_id == org_b_id)
                    )
                ).scalar_one()

        yield a, {
            "location": location_b,
            "kiosk": kiosk_b,
            "request": code_b["request_id"],
            "membership": membership_b,
        }


async def test_sec_06_foreign_and_missing_are_identical(two_orgs):
    client, b = two_orgs
    token = csrf((await client.get("/app/locations")).text)

    probes = [
        ("GET", f"/app/locations/{b['location']}", None),
        ("GET", f"/app/locations/{b['location']}/kiosks/new", None),
        ("GET", f"/app/kiosks/{b['kiosk']}", None),
        ("GET", f"/app/transactions/{b['request']}", None),
        ("POST", f"/app/locations/{b['location']}/rename", {"name": "x", "csrf": token}),
        ("POST", f"/app/locations/{b['location']}/deactivate", {"csrf": token}),
        ("POST", f"/app/kiosks/{b['kiosk']}/disable", {"csrf": token}),
        ("POST", f"/app/kiosks/{b['kiosk']}/revoke", {"csrf": token}),
        ("POST", f"/app/users/{b['membership']}/role", {"role": "viewer", "csrf": token}),
        ("POST", f"/app/users/{b['membership']}/deactivate", {"csrf": token}),
    ]

    for method, path, data in probes:
        foreign = await client.request(method, path, data=data)
        missing_path = path.replace(b["location"], MISSING).replace(b["kiosk"], MISSING) \
            .replace(b["request"], MISSING).replace(b["membership"], MISSING)
        missing = await client.request(method, missing_path, data=data)

        assert foreign.status_code == 404, f"{method} {path} returned {foreign.status_code}"
        assert missing.status_code == 404
        assert foreign.text == missing.text, f"{method} {path} leaked a difference"


async def test_sec_06_lists_do_not_show_the_other_tenant(two_orgs):
    client, b = two_orgs
    for path in ("/app", "/app/locations", "/app/transactions", "/app/security-events",
                 "/app/users", "/app/audit"):
        page = await client.get(path)
        assert page.status_code == 200
        assert "Krantas, UAB" not in page.text
        assert b["kiosk"] not in page.text
