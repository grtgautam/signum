"""Kiosk rotation, a closed shop, the CSV export and the operator log.

The three shop actions keep every row: a rotation replaces one hash, a close
changes one status, and an export reads what is already stored.
"""

import csv
import io

import httpx
from sqlalchemy import select

from conftest import (
    BASE, PASSWORD, csrf, enrol_kiosk, first_location, issue_code, kiosk_headers,
    make_org, signin, signin_attempt,
)

from app.db import SessionLocal, get_session
from app.ids import new_id
from app.main import app
from app.models import AuditLog, Membership, Organisation, User
from app.security import passwords


async def _pay_once(client, kiosk_id, secret):
    issued = await issue_code(client, kiosk_id, secret)
    phone = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=BASE, follow_redirects=True
    )
    await phone.__aenter__()
    path = issued["address"].split(BASE, 1)[-1]
    page = await phone.get(path)
    assert page.status_code == 200, page.text
    paid = await phone.post("/pay/session/pay")
    assert paid.status_code == 200 and "Payment complete" in paid.text
    return issued


async def test_rotating_a_kiosk_secret_refuses_the_old_one(client):
    await make_org()
    await signin(client)
    location_id = await first_location(client)
    kiosk_id, secret = await enrol_kiosk(client, location_id)
    token = csrf((await client.get(f"/app/kiosks/{kiosk_id}")).text)

    rotated = await client.post(f"/app/kiosks/{kiosk_id}/rotate", data={"csrf": token})
    assert rotated.status_code == 200
    assert "cannot be shown again" in rotated.text
    new_secret = rotated.text.split("<dt>Sign-in code</dt><dd><code>", 1)[1].split("</code>", 1)[0]
    assert new_secret.startswith("ksk_") and new_secret != secret

    old = await client.get("/kiosk/api/me", headers=kiosk_headers(kiosk_id, secret))
    assert old.status_code == 401
    new = await client.get("/kiosk/api/me", headers=kiosk_headers(kiosk_id, new_secret))
    assert new.status_code == 200

    async with SessionLocal() as session:
        rows = (
            await session.execute(select(AuditLog).where(AuditLog.action == "kiosk.secret_rotated"))
        ).scalars().all()
    assert len(rows) == 1 and rows[0].target


async def test_rotating_a_secret_needs_the_token(client):
    await make_org()
    await signin(client)
    kiosk_id, _ = await enrol_kiosk(client, await first_location(client))
    response = await client.post(f"/app/kiosks/{kiosk_id}/rotate")
    assert response.status_code == 400
    assert "expired" in response.text


async def test_closing_the_shop_stops_codes_and_signin_then_reopens(client):
    org = await make_org()
    await signin(client)
    kiosk_id, secret = await enrol_kiosk(client, await first_location(client))
    issued = await issue_code(client, kiosk_id, secret)
    token = csrf((await client.get("/app/settings")).text)

    closed = await client.post(
        "/app/settings/close", data={"confirm": "Evertas, UAB", "csrf": token}
    )
    assert closed.status_code == 303

    # the kiosk and the customer page now say the shop is closed
    code = await client.post(
        "/kiosk/api/codes", json={"amount_minor": 500, "currency": "EUR"},
        headers=kiosk_headers(kiosk_id, secret),
    )
    assert code.status_code == 409 and "closed" in code.text.lower()
    phone = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=BASE, follow_redirects=True
    )
    path = issued["address"].split(BASE, 1)[-1]
    page = await phone.get(path)
    assert "This shop is closed." in page.text

    # the console is closed, and a new sign-in is refused
    console = await client.get("/app")
    assert console.status_code == 503
    assert "is closed" in console.text
    blocked = await signin_attempt(client, org["email"], PASSWORD)
    assert blocked.status_code == 403
    assert "closed" in blocked.text

    # the owner reopens from the same page
    reopen_token = csrf(console.text)
    reopened = await client.post("/app/settings/reopen", data={"csrf": reopen_token})
    assert reopened.status_code == 303
    assert (await client.get("/app")).status_code == 200
    assert (await client.get("/kiosk/api/me", headers=kiosk_headers(kiosk_id, secret))).status_code == 200


async def test_closing_needs_the_exact_shop_name(client):
    await make_org()
    await signin(client)
    token = csrf((await client.get("/app/settings")).text)
    response = await client.post("/app/settings/close", data={"confirm": "Everta", "csrf": token})
    assert response.status_code == 400
    assert "exactly" in response.text
    assert "Type the organisation name exactly" in response.text
    assert (await client.get("/app")).status_code == 200


async def test_csv_export_has_one_row_per_transaction(client):
    await make_org()
    await signin(client)
    kiosk_id, secret = await enrol_kiosk(client, await first_location(client))
    issued = await _pay_once(client, kiosk_id, secret)

    page = await client.get("/app/transactions")
    response = await client.post(
        "/app/transactions/export", data={"csrf": csrf(page.text)}
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert "signum-evertas-uab-" in response.headers["content-disposition"]

    rows = list(csv.reader(io.StringIO(response.text)))
    assert rows[0] == ["created_at", "amount", "currency", "status", "location", "kiosk",
                       "request_id", "context_type", "context_label", "context_value",
                       "context_display", "payment_ref", "gateway_reference"]
    assert len(rows) == 2
    row = rows[1]
    assert row[1] == "5.00" and row[2] == "EUR" and row[3] == "approved"
    assert row[4] == "Parking, Kaunas" and row[5] == "Kiosk 2"
    assert row[6] == issued["request_id"]
    assert row[7:11] == ["", "", "", ""]  # this kiosk asks for no context


async def test_csv_export_is_owner_only(client):
    org = await make_org()
    async with SessionLocal() as session:
        user = User(
            id=new_id(), email="viewer@example.test",
            password_hash=await passwords.hash_password_async(PASSWORD),
        )
        session.add(user)
        await session.flush()
        session.add(
            Membership(id=new_id(), organisation_id=org["org_id"], user_id=user.id, role="viewer")
        )
        await session.commit()

    await signin(client, "viewer@example.test")
    page = await client.get("/app/transactions")
    response = await client.post(
        "/app/transactions/export", data={"csrf": csrf(page.text)}
    )
    assert response.status_code == 403


async def test_csv_export_refuses_more_than_a_year(client):
    await make_org()
    await signin(client)
    page = await client.get("/app/transactions")
    response = await client.post(
        "/app/transactions/export",
        data={"csrf": csrf(page.text), "start": "2024-01-01", "end": "2026-01-01"},
    )
    assert response.status_code == 400
    assert "one year or less" in response.text


async def test_operator_actions_are_written_and_shown(client):
    org = await make_org(email="ops@example.test")
    async with SessionLocal() as session:
        user = await session.get(User, org["user_id"])
        user.is_operator = True
        await session.commit()

    await signin(client, "ops@example.test")
    page = await client.get("/ops")
    assert page.status_code == 200
    assert "Signed in to the operator console" in page.text
    assert "ops.signin" not in page.text
    token = csrf(page.text)

    suspended = await client.post(
        f"/ops/organisations/{org['org_id']}/suspend", data={"csrf": token}
    )
    assert suspended.status_code == 303
    page = await client.get("/ops")
    assert "Suspended organisation" in page.text
    assert "ops.shop_suspended" not in page.text
    assert "Evertas, UAB" in page.text

    async with SessionLocal() as session:
        rows = (
            await session.execute(
                select(AuditLog).where(AuditLog.organisation_id.is_(None))
            )
        ).scalars().all()
    actions = {row.action for row in rows}
    assert {"ops.signin", "ops.shop_suspended"} <= actions


async def test_the_500_page_says_when_the_database_is_down():
    from sqlalchemy.exc import OperationalError

    class BrokenSession:
        async def execute(self, *args, **kwargs):
            raise OperationalError("SELECT 1", {}, Exception("connection refused"))

        async def get(self, *args, **kwargs):
            raise OperationalError("SELECT 1", {}, Exception("connection refused"))

    async def broken():
        yield BrokenSession()

    app.dependency_overrides[get_session] = broken
    try:
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url=BASE) as client:
            response = await client.get("/.well-known/signum/0123456789AB.json")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 500
    assert "database is not reachable" in response.text
    assert "Error code" in response.text
    assert "Payment reference" not in response.text
    assert "data-copy" not in response.text
