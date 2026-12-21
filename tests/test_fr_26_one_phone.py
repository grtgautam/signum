"""FR-26: the phone that scanned first keeps the code; a second phone is refused.

One code, one paying phone. The first browser gets an http-only session cookie
tied to the code, so it may reopen the payment page until it pays or the code
expires. A second browser gets the refusal page, and the attempt is recorded.
"""

import time

import httpx
from sqlalchemy import select

from conftest import BASE, enrol_kiosk, first_location, issue_code, make_org, signin

from app.main import app
from app.models import SecurityEvent
from app.services import payments


def another_phone() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE)


async def events_of(kind: str, db) -> int:
    rows = (
        await db.execute(select(SecurityEvent).where(SecurityEvent.type == kind))
    ).scalars()
    return len(list(rows))


async def setup(client):
    await make_org()
    await signin(client)
    kiosk_id, secret = await enrol_kiosk(client, await first_location(client))
    return await issue_code(client, kiosk_id, secret)


async def test_fr_26_the_same_phone_reopens_its_code(client, db):
    data = await setup(client)
    first = await client.get(data["address"], follow_redirects=False)
    assert first.status_code == 303

    again = await client.get(data["address"], follow_redirects=False)
    assert again.status_code == 303
    assert again.headers["location"].startswith("/pay/session")

    page = await client.get("/pay/session")
    assert page.status_code == 200
    assert "5.00 EUR" in page.text

    # no second scan and no second-device row: nothing happened twice
    assert await events_of("repeated_scan", db) == 0
    assert await events_of("code_second_device", db) == 0


async def test_fr_26_a_second_phone_is_refused_and_recorded(client, db):
    data = await setup(client)
    assert (await client.get(data["address"], follow_redirects=False)).status_code == 303

    async with another_phone() as phone:
        response = await phone.get(data["address"])
    assert response.status_code == 200
    assert response.headers["X-Refusal-Reason"] == "used"
    assert "This code has already been used." in response.text
    assert "/pay/session/pay" not in response.text
    assert await events_of("code_second_device", db) == 1


async def test_fr_26_a_second_phone_after_payment_is_refused(client):
    data = await setup(client)
    await client.get(data["address"], follow_redirects=False)
    paid = await client.post("/pay/session/pay", follow_redirects=True)
    assert paid.status_code == 200 and "Payment complete" in paid.text

    async with another_phone() as phone:
        response = await phone.get(data["address"])
    assert response.status_code == 200
    assert "This code has already been used." in response.text


async def test_fr_26_qr_expiry_closes_other_phone_but_same_phone_resumes(
    client, monkeypatch
):
    data = await setup(client)
    await client.get(data["address"], follow_redirects=False)

    # Move the clock past the 90 seconds without touching the signed row.
    real_time = time.time()

    class Clock:
        @staticmethod
        def time() -> float:
            return real_time + 200

    monkeypatch.setattr(payments, "time", Clock)

    # The phone that scanned first may reopen its own code after the
    # QR window: its payment session is the longer clock.
    same = await client.get(data["address"], follow_redirects=False)
    assert same.status_code == 303
    assert same.headers["location"].startswith("/pay/session")

    async with another_phone() as phone:
        other = await phone.get(data["address"])
    assert other.headers["X-Refusal-Reason"] == "expired"


async def test_fr_26_a_cookie_cannot_open_another_code(client, db):
    first = await setup(client)
    assert (await client.get(first["address"], follow_redirects=False)).status_code == 303

    kiosk_id, secret = await enrol_kiosk(client, await first_location(client), name="Kiosk 3")
    second = await issue_code(client, kiosk_id, secret, amount_minor=250)

    async with another_phone() as phone:
        assert (await phone.get(second["address"], follow_redirects=False)).status_code == 303

    # the first phone holds the cookie of the first code only
    blocked = await client.get(second["address"], follow_redirects=False)
    assert blocked.status_code == 200
    assert blocked.headers["X-Refusal-Reason"] == "used"
    assert await events_of("code_second_device", db) == 1

    # and it still opens its own code
    own = await client.get(first["address"], follow_redirects=False)
    assert own.status_code == 303
