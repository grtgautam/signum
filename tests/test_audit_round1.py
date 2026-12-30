"""Round 1 audit: one test for each defect that was fixed.

Each test fails on the code before the fix and passes after it.
"""

import asyncio
import base64
import re
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import func, select, text

from conftest import (
    BASE, PASSWORD, accept_invite, csrf, enrol_kiosk, first_location, form_csrf, issue_code,
    make_org, register, signin,
)
from app.db import SessionLocal
from app.main import app
from app.models import Membership, MembershipLocation, PaymentRequest, Transaction
from app.services import gateway, payments
from app.settings import get_settings


async def _issued_and_scanned(client) -> tuple[str, str, str]:
    """A kiosk code that has been scanned once. Returns request id, payload, sig."""
    await make_org()
    await signin(client)
    kiosk_id, secret = await enrol_kiosk(client, await first_location(client))
    data = await issue_code(client, kiosk_id, secret)
    payload_b64, signature_b64 = data["address"].split("/pay/", 1)[1].rsplit(".", 1)
    async with SessionLocal() as session:
        outcome = await payments.open_address(
            session, payload_b64=payload_b64, signature_b64=signature_b64,
            source_address="127.0.0.1", settings=get_settings(),
        )
    assert isinstance(outcome, payments.Accepted)
    return data["request_id"], payload_b64, signature_b64


# --------------------------------------------------------------- payment states
async def test_two_scans_of_one_code_accept_exactly_one(client):
    await make_org()
    await signin(client)
    kiosk_id, secret = await enrol_kiosk(client, await first_location(client))
    data = await issue_code(client, kiosk_id, secret)
    payload_b64, signature_b64 = data["address"].split("/pay/", 1)[1].rsplit(".", 1)

    async def scan():
        async with SessionLocal() as session:
            return await payments.open_address(
                session, payload_b64=payload_b64, signature_b64=signature_b64,
                source_address="127.0.0.1", settings=get_settings(),
            )

    first, second = await asyncio.gather(scan(), scan())
    kinds = sorted(type(outcome).__name__ for outcome in (first, second))
    assert kinds == ["Accepted", "Refusal"]
    refused = first if isinstance(first, payments.Refusal) else second
    assert refused.reason == "used"


async def test_a_gateway_error_releases_the_claim(client, monkeypatch):
    request_id, _payload, _signature = await _issued_and_scanned(client)

    async def boom(**_kwargs):
        raise RuntimeError("gateway down")

    monkeypatch.setattr(gateway, "charge", boom)
    async with SessionLocal() as session:
        row = await session.get(PaymentRequest, request_id)
        try:
            await payments.pay(session, row)
            raise AssertionError("the error must reach the caller")
        except RuntimeError:
            pass

    async with SessionLocal() as session:
        row = await session.get(PaymentRequest, request_id)
        assert row.status == "scanned"

    monkeypatch.undo()
    async with SessionLocal() as session:
        row = await session.get(PaymentRequest, request_id)
        outcome = await payments.pay(session, row)
    assert outcome.kind == "paid"


async def test_a_stale_paying_row_can_be_claimed_again(client):
    request_id, _payload, _signature = await _issued_and_scanned(client)
    async with SessionLocal() as session:
        row = await session.get(PaymentRequest, request_id)
        row.status = "paying"
        row.scanned_at = datetime.now(timezone.utc) - timedelta(minutes=5)
        await session.commit()

    async with SessionLocal() as session:
        row = await session.get(PaymentRequest, request_id)
        outcome = await payments.pay(session, row)
    assert outcome.kind == "paid"

    async with SessionLocal() as session:
        count = (
            await session.execute(
                select(func.count()).select_from(Transaction).where(
                    Transaction.payment_request_id == request_id
                )
            )
        ).scalar_one()
    assert count == 1


# -------------------------------------------------------------------- sessions
async def test_signout_needs_the_csrf_token(client):
    await make_org()
    await signin(client)

    refused = await client.post("/signout")
    assert refused.status_code == 400
    assert "expired" in refused.text

    page = await client.get("/signout")
    token = csrf(page.text)
    done = await client.post("/signout", data={"csrf": token}, follow_redirects=False)
    assert done.status_code == 303
    assert "sess=" in done.headers["set-cookie"]


# ---------------------------------------------------------------- bad input, 400
async def test_register_rejects_an_overlong_org_name(client):
    response = await register(
        client, org_name="A" * 300, email="long@example.test",
        password=PASSWORD, location_name="Shop",
    )
    assert response.status_code == 400
    assert "2 to 120 characters" in response.text


async def test_register_rejects_a_bad_email(client):
    response = await register(
        client, org_name="Evertas, UAB", email="a" * 500 + "@example.test",
        password=PASSWORD, location_name="Shop",
    )
    assert response.status_code == 400
    assert "valid email" in response.text


async def test_invite_rejects_a_bad_email(client):
    await make_org()
    await signin(client)
    token = csrf((await client.get("/app/users")).text)
    response = await client.post(
        "/app/users/invite",
        data={"email": "not-an-address", "role": "owner", "csrf": token},
    )
    assert response.status_code == 400
    assert "valid email" in response.text


async def test_a_duplicate_kiosk_name_is_a_form_error(client):
    await make_org()
    await signin(client)
    location_id = await first_location(client)
    await enrol_kiosk(client, location_id, name="Kiosk 2")
    token = csrf((await client.get("/app/locations")).text)
    response = await client.post(
        f"/app/locations/{location_id}/kiosks/new",
        data={"name": "Kiosk 2", "csrf": token},
    )
    assert response.status_code == 400
    assert "already exists" in response.text


async def test_a_kiosk_name_that_is_too_long_is_a_form_error(client):
    await make_org()
    await signin(client)
    location_id = await first_location(client)
    token = csrf((await client.get("/app/locations")).text)
    response = await client.post(
        f"/app/locations/{location_id}/kiosks/new",
        data={"name": "K" * 300, "csrf": token},
    )
    assert response.status_code == 400
    assert "1 to 120 characters" in response.text


async def test_an_overlong_kiosk_id_is_a_bad_signature_and_not_a_500(client):
    await make_org()
    payload = "v1|AAAAAAAAAAAAA|" + "K" * 40 + "|500|EUR|1790000000|1790000090|"
    payload += "A" * 22 + "|BBBBBBBBBBBBB"
    token = base64.urlsafe_b64encode(payload.encode()).rstrip(b"=").decode()
    signature = base64.urlsafe_b64encode(b"\x00" * 64).rstrip(b"=").decode()

    response = await client.get(f"/pay/{token}.{signature}")
    assert response.status_code == 200
    assert response.headers["X-Refusal-Reason"] == "bad-signature"


# ------------------------------------------------------------------ invitations
async def test_a_reinvited_member_keeps_one_location_link(client):
    await make_org()
    await signin(client)
    location_id = await first_location(client)
    token = csrf((await client.get("/app/users")).text)
    first = await client.post(
        "/app/users/invite",
        data={"email": "staff@example.test", "role": "viewer",
              "location_ids": [location_id], "csrf": token},
    )
    link = re.search(r"/invite/([A-Za-z0-9_\-]+)", first.text).group(1)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url=BASE) as guest:
        joined = await accept_invite(guest, link)
    assert joined.status_code == 303

    async with SessionLocal() as session:
        membership = (
            await session.execute(select(Membership).where(Membership.role == "viewer"))
        ).scalar_one()
        membership_id = membership.id

    token = csrf((await client.get("/app/users")).text)
    off = await client.post(f"/app/users/{membership_id}/deactivate", data={"csrf": token})
    assert off.status_code == 303

    again = await client.post(
        "/app/users/invite",
        data={"email": "staff@example.test", "role": "viewer",
              "location_ids": [location_id], "csrf": token},
    )
    link = re.search(r"/invite/([A-Za-z0-9_\-]+)", again.text).group(1)
    async with httpx.AsyncClient(transport=transport, base_url=BASE) as guest:
        back = await accept_invite(guest, link)
    assert back.status_code == 303

    async with SessionLocal() as session:
        links = (
            await session.execute(
                select(func.count()).select_from(MembershipLocation).where(
                    MembershipLocation.membership_id == membership_id
                )
            )
        ).scalar_one()
    assert links == 1


async def test_sign_in_register_and_invite_need_their_own_token(client):
    await make_org()

    no_token = await client.post(
        "/signin", data={"email": "owner@example.test", "password": PASSWORD}
    )
    assert no_token.status_code == 400
    assert "expired" in no_token.text

    no_token = await client.post(
        "/register", data={"org_name": "Evertas, UAB", "email": "new@example.test",
                            "password": PASSWORD, "location_name": "Shop"}
    )
    assert no_token.status_code == 400

    token = await form_csrf(client, "/signin")
    signed = await client.post(
        "/signin", data={"email": "owner@example.test", "password": PASSWORD, "csrf": token},
        follow_redirects=False,
    )
    assert signed.status_code == 303
    replay = await client.post(
        "/signin", data={"email": "owner@example.test", "password": PASSWORD, "csrf": token},
        follow_redirects=False,
    )
    assert replay.status_code == 400


def test_today_starts_at_vilnius_midnight(monkeypatch):
    import os
    import time
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo

    from app import access

    original = os.environ.get("TZ")
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    time.tzset()
    try:
        start = access.today_start()
        # The console day follows Vilnius, not the server's TZ setting.
        vilnius_midnight = datetime.now(ZoneInfo("Europe/Vilnius")).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        assert start == vilnius_midnight.astimezone(timezone.utc)
    finally:
        if original is None:
            monkeypatch.delenv("TZ", raising=False)
        else:
            monkeypatch.setenv("TZ", original)
        time.tzset()


# ------------------------------------------------------------- public pages
async def test_privacy_and_faq_are_linked_from_every_public_page(client):
    for path in ("/", "/privacy", "/faq", "/verify", "/signin", "/register",
                 "/kiosk", "/signout", "/this-page-does-not-exist"):
        page = await client.get(path)
        assert 'href="/privacy"' in page.text, path
        assert 'href="/faq"' in page.text, path


# ---------------------------------------------------------- round 3: the last pass
async def test_kiosk_connect_form_never_puts_the_secret_in_a_url(client):
    page = await client.get("/kiosk")
    form = page.text.split('id="connect-form"', 1)[1].split(">", 1)[0]
    assert 'method="post"' in form
    posted = await client.post(
        "/kiosk", data={"kiosk_id": "43VRPM7HVQ27", "secret": "ksk_leaked"}
    )
    assert posted.status_code == 405


async def test_payment_requests_have_an_organisation_index(db):
    rows = (
        await db.execute(
            text("select indexname from pg_indexes where tablename = 'payment_requests'")
        )
    ).scalars().all()
    assert "payment_requests_org_idx" in rows


async def test_console_pages_carry_the_slim_footer(client):
    await make_org()
    await signin(client)
    for path in ("/app", "/app/transactions", "/app/security-events", "/app/locations",
                 "/app/kiosks", "/app/settings", "/app/users", "/app/audit", "/app/me"):
        page = await client.get(path)
        assert page.status_code == 200, path
        assert 'class="lp-footer dash-footer"' in page.text, path
        assert "no real money moves" not in page.text, path
        assert 'href="/safety"' in page.text, path
        assert 'href="/privacy"' in page.text, path
        assert 'href="/faq"' in page.text, path


async def test_landing_asks_the_faq_question_before_the_footer(client):
    page = await client.get("/")
    assert page.text.index("Questions?") < page.text.index('<footer class="lp-footer"')
    assert 'href="/faq"' in page.text[page.text.index("Questions?"):]
