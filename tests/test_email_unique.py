"""One email address, one account: case-insensitive and trimmed.

The database already has the unique index users_email_uq on
lower(email) (from the initial schema). These tests pin it down:
registration refuses case/whitespace variants with a plain message,
a double submit creates exactly one account, and the invitation flow
normalises the address and never creates a second user for it.
"""

import asyncio
import re

import httpx
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from conftest import BASE, PASSWORD, csrf, first_location, make_org, signin

from app.db import SessionLocal
from app.ids import new_id
from app.main import app
from app.models import Invitation, Membership, Organisation, User
from app.services import orgs

DUPLICATE_MESSAGE = "This email is already registered. Sign in instead."


def register_data(email: str, **extra) -> dict:
    return {
        "email": email, "password": PASSWORD, "org_name": "Neo Org, UAB",
        "business_type": "other", "location_name": "Main location",
        "agree_terms": "1", **extra,
    }


async def register_post(client: httpx.AsyncClient, email: str):
    page = await client.get("/register")
    return await client.post(
        "/register",
        data={**register_data(email), "csrf": csrf(page.text)},
        follow_redirects=False,
    )


async def test_register_case_and_whitespace_variants_are_refused(client):
    first = await register_post(client, "Neo@X.com")
    assert first.status_code == 303, first.text
    assert first.headers["location"] == "/signin/totp/setup"
    async with SessionLocal() as db:
        stored = (await db.execute(select(User))).scalars().all()
        assert [user.email for user in stored] == ["neo@x.com"]

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=BASE
    ) as second:
        for variant in (" neo@x.com ", "NEO@X.COM", "Neo@x.com"):
            response = await register_post(second, variant)
            assert response.status_code == 400, (variant, response.text)
            assert DUPLICATE_MESSAGE in response.text
    async with SessionLocal() as db:
        assert (await db.execute(select(func.count()).select_from(User))).scalar_one() == 1
        assert (
            await db.execute(select(func.count()).select_from(Organisation))
        ).scalar_one() == 1


async def test_register_double_submit_race_creates_one_account():
    async def submit(email: str):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=BASE
        ) as c:
            page = await c.get("/register")
            return await c.post(
                "/register",
                data={**register_data(email), "csrf": csrf(page.text)},
                follow_redirects=False,
            )

    first, second = await asyncio.gather(
        submit("race@example.test"), submit(" RACE@example.test ")
    )
    statuses = sorted([first.status_code, second.status_code])
    assert statuses == [303, 400]
    loser = first if first.status_code == 400 else second
    assert DUPLICATE_MESSAGE in loser.text
    async with SessionLocal() as db:
        assert (await db.execute(select(func.count()).select_from(User))).scalar_one() == 1
        assert (
            await db.execute(select(func.count()).select_from(Organisation))
        ).scalar_one() == 1
        stored = (await db.execute(
            select(func.count()).select_from(User).where(
                func.lower(User.email) == "race@example.test"
            )
        )).scalar_one()
        assert stored == 1


async def test_users_email_unique_index_is_case_insensitive(db):
    indexdef = (
        await db.execute(
            text("select indexdef from pg_indexes where indexname = 'users_email_uq'")
        )
    ).scalar_one_or_none()
    assert indexdef is not None
    assert "UNIQUE" in indexdef.upper() and "lower" in indexdef.lower()

    info = await make_org(email="Neo@X.com")
    found = await orgs.user_by_email(db, "  neo@x.com  ")
    assert found is not None and found.id == info["user_id"]
    # The database itself rejects a second row differing only in case.
    async with SessionLocal() as other:
        other.add(User(id=new_id(), email="NEO@X.COM", password_hash="x"))
        with pytest.raises(IntegrityError):
            await other.commit()
        await other.rollback()


async def test_invite_normalises_address_and_never_creates_second_user(client):
    owner = await make_org(email="owner@example.test")
    guest = await make_org(email="guest@example.test", org_name="Guest, UAB")
    await signin(client, "owner@example.test")
    location_id = await first_location(client)
    token = csrf((await client.get("/app/users")).text)
    invited = await client.post(
        "/app/users/invite",
        data={"email": "  Guest@EXAMPLE.test  ", "role": "viewer",
              "location_ids": [location_id], "csrf": token},
    )
    assert invited.status_code == 200, invited.text
    async with SessionLocal() as db:
        invitation = (await db.execute(select(Invitation))).scalar_one()
        assert invitation.email == "guest@example.test"
    link = re.search(r"/invite/([A-Za-z0-9_\-]+)", invited.text).group(1)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=BASE
    ) as other:
        page = await other.get(f"/invite/{link}")
        assert page.status_code == 200
        assert "An account already exists" in page.text
        accepted = await other.post(
            f"/invite/{link}",
            data={"password": PASSWORD, "csrf": csrf(page.text)},
            follow_redirects=False,
        )
        assert accepted.status_code == 303, accepted.text
        # Existing enrolled account: password plus its TOTP code next.
        assert accepted.headers["location"] == "/signin/totp"
    async with SessionLocal() as db:
        # Still exactly two accounts: the owner and the existing guest.
        assert (await db.execute(select(func.count()).select_from(User))).scalar_one() == 2
        assert set((await db.execute(
            select(User.email)
        )).scalars().all()) == {"owner@example.test", "guest@example.test"}
        guest_member = (await db.execute(
            select(Membership).where(
                Membership.organisation_id == owner["org_id"],
                Membership.user_id == guest["user_id"],
            )
        )).scalar_one_or_none()
        assert guest_member is not None


async def test_invite_active_member_case_and_space_variant_refused(client):
    await make_org(email="owner@example.test")
    await signin(client)
    token = csrf((await client.get("/app/users")).text)
    response = await client.post(
        "/app/users/invite",
        data={"email": "  OWNER@example.test ", "role": "owner", "csrf": token},
    )
    assert response.status_code == 400
    assert "already belongs to this organisation" in response.text
