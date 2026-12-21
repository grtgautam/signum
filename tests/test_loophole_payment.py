"""Payment loopholes: claim lease, kiosk cancel, issue idempotency,
duplicate live context, scan flood, same-phone reopen, pinned
currency/description. Each test fails on the code before the fix.
"""

import asyncio
import time as time_mod
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import func, select, update

from conftest import enrol_kiosk, first_location, issue_code, kiosk_headers, make_org, signin
from app.db import SessionLocal
from app.models import Kiosk, Location, Organisation, PaymentRequest, SecurityEvent, Transaction
from app.security import payload as payload_mod
from app.services import events, gateway, payments

ROOT = Path(__file__).resolve().parent.parent
JS = (ROOT / "app/static/kiosk.js").read_text()


async def _kiosk(client, *, context_type=None):
    info = await make_org()
    await signin(client)
    kiosk_id, secret = await enrol_kiosk(client, await first_location(client))
    if context_type:
        async with SessionLocal() as session:
            await session.execute(
                update(Kiosk).where(Kiosk.id == kiosk_id).values(
                    context_type=context_type, context_label="Vehicle plate"
                )
            )
            await session.commit()
    return info, kiosk_id, secret


async def _row(request_id):
    async with SessionLocal() as session:
        return await session.get(PaymentRequest, request_id)


async def _set(request_id, **values):
    async with SessionLocal() as session:
        await session.execute(
            update(PaymentRequest).where(PaymentRequest.id == request_id).values(**values)
        )
        await session.commit()


async def _txn_count(request_id):
    async with SessionLocal() as session:
        return (
            await session.execute(
                select(func.count()).select_from(Transaction).where(
                    Transaction.payment_request_id == request_id
                )
            )
        ).scalar_one()


async def _scanned(client, kiosk_id, secret, **issue_kwargs):
    data = await issue_code(client, kiosk_id, secret, **issue_kwargs)
    opened = await client.get(data["address"], follow_redirects=False)
    assert opened.status_code == 303, opened.text
    return data


# ---------------------------------------------------------- pay claim lease
async def test_concurrent_pay_after_long_scan_wait_charges_once(client, monkeypatch):
    """Scanned 5 minutes ago, then two Pay submits at once.

    The old lease ran from scanned_at, so the second submit could
    steal the first claim instantly and both reached the gateway.
    """
    _info, kiosk_id, secret = await _kiosk(client)
    data = await _scanned(client, kiosk_id, secret)
    await _set(
        data["request_id"],
        scanned_at=datetime.now(timezone.utc) - timedelta(minutes=5),
    )
    charges = []

    async def slow_charge(**kwargs):
        charges.append(kwargs)
        await asyncio.sleep(0.25)
        return gateway.ChargeResult(
            approved=True, reference=gateway.reference_for(kwargs["request_id"]),
            detail="Simulated approval",
        )

    monkeypatch.setattr(gateway, "charge", slow_charge)

    async def pay_once():
        async with SessionLocal() as session:
            row = await session.get(PaymentRequest, data["request_id"])
            return await payments.pay(session, row)

    first, second = await asyncio.gather(pay_once(), pay_once())
    assert sorted(o.kind for o in (first, second)) == ["already", "paid"]
    assert len(charges) == 1
    assert await _txn_count(data["request_id"]) == 1
    assert (await _row(data["request_id"])).status == "paid"


async def test_fresh_claim_cannot_be_stolen_but_stale_claim_reclaims(client):
    _info, kiosk_id, secret = await _kiosk(client)
    data = await _scanned(client, kiosk_id, secret)
    now = datetime.now(timezone.utc)
    await _set(data["request_id"], status="paying", pay_claimed_at=now,
               scanned_at=now - timedelta(minutes=5))
    async with SessionLocal() as session:
        row = await session.get(PaymentRequest, data["request_id"])
        outcome = await payments.pay(session, row)
    assert outcome.kind == "already"
    assert await _txn_count(data["request_id"]) == 0

    await _set(
        data["request_id"],
        pay_claimed_at=now - timedelta(seconds=payments.PAY_CLAIM_LEASE_SECONDS + 5),
    )
    async with SessionLocal() as session:
        row = await session.get(PaymentRequest, data["request_id"])
        outcome = await payments.pay(session, row)
    assert outcome.kind == "paid"
    assert await _txn_count(data["request_id"]) == 1


async def test_pay_claim_rechecks_session_org_kiosk_location(client):
    info, kiosk_id, secret = await _kiosk(client)
    data = await _scanned(client, kiosk_id, secret)
    row = await _row(data["request_id"])

    async def try_pay():
        async with SessionLocal() as session:
            fresh = await session.get(PaymentRequest, data["request_id"])
            return await payments.pay(session, fresh)

    # Session expired between page load and Pay.
    await _set(data["request_id"],
               session_expires_at=datetime.now(timezone.utc) - timedelta(seconds=1))
    assert (await try_pay()).kind == "already"
    await _set(data["request_id"], session_expires_at=row.session_expires_at)

    # Organisation suspended, kiosk disabled, location inactive.
    async with SessionLocal() as session:
        await session.execute(
            update(Organisation).where(Organisation.id == info["org_id"])
            .values(status="suspended")
        )
        await session.commit()
    assert (await try_pay()).kind == "already"
    async with SessionLocal() as session:
        await session.execute(
            update(Organisation).where(Organisation.id == info["org_id"])
            .values(status="active")
        )
        await session.execute(
            update(Kiosk).where(Kiosk.id == kiosk_id).values(status="disabled")
        )
        await session.commit()
    assert (await try_pay()).kind == "already"
    async with SessionLocal() as session:
        await session.execute(
            update(Kiosk).where(Kiosk.id == kiosk_id).values(status="active")
        )
        kiosk = await session.get(Kiosk, kiosk_id)
        await session.execute(
            update(Location).where(Location.id == kiosk.location_id)
            .values(status="inactive")
        )
        await session.commit()
    assert (await try_pay()).kind == "already"

    assert (await _row(data["request_id"])).status == "scanned"
    assert await _txn_count(data["request_id"]) == 0


# ------------------------------------------------------------- kiosk cancel
async def test_kiosk_back_cancels_issued_code_for_real(client):
    _info, kiosk_id, secret = await _kiosk(client)
    headers = kiosk_headers(kiosk_id, secret)
    data = await issue_code(client, kiosk_id, secret)

    cancelled = await client.post(
        f"/kiosk/api/codes/{data['request_id']}/cancel", json={}, headers=headers
    )
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["status"] == "cancelled"
    row = await _row(data["request_id"])
    assert row.status == "expired" and row.cancelled_at is not None

    # The old QR is dead, and says cancelled, not expired.
    scan = await client.get(data["address"], follow_redirects=False)
    assert scan.headers["x-refusal-detail"] == "cancelled"
    status = await client.get(
        f"/kiosk/api/codes/{data['request_id']}/status", headers=headers
    )
    assert status.json()["status"] == "cancelled"

    # Idempotent repeat; unauthenticated and unknown are refused.
    again = await client.post(
        f"/kiosk/api/codes/{data['request_id']}/cancel", json={}, headers=headers
    )
    assert again.status_code == 200 and again.json()["already"] is True
    assert (await client.post(
        f"/kiosk/api/codes/{data['request_id']}/cancel", json={}
    )).status_code == 401
    assert (await client.post(
        "/kiosk/api/codes/AAAAAAAAAAAA/cancel", json={}, headers=headers
    )).status_code == 404


async def test_kiosk_cancel_scanned_kills_phone_session_and_paying_is_kept(client):
    _info, kiosk_id, secret = await _kiosk(client)
    headers = kiosk_headers(kiosk_id, secret)
    data = await _scanned(client, kiosk_id, secret)

    cancelled = await client.post(
        f"/kiosk/api/codes/{data['request_id']}/cancel", json={}, headers=headers
    )
    assert cancelled.status_code == 200, cancelled.text
    # The phone that scanned can no longer pay it.
    paid = await client.post("/pay/session/pay", follow_redirects=False)
    assert paid.headers.get("x-refusal-detail") == "cancelled"
    assert await _txn_count(data["request_id"]) == 0

    # Scanned race the other way: payment already claimed the code,
    # so Back must not clear it.
    second = await _scanned(client, kiosk_id, secret)
    await _set(second["request_id"], status="paying",
               pay_claimed_at=datetime.now(timezone.utc))
    refused = await client.post(
        f"/kiosk/api/codes/{second['request_id']}/cancel", json={}, headers=headers
    )
    assert refused.status_code == 409
    assert refused.json()["status"] == "paying"
    assert (await _row(second["request_id"])).status == "paying"


def test_kiosk_js_back_cancels_and_issue_is_idempotent():
    assert "/cancel" in JS and "backToAmounts" in JS
    assert "idempotency_key: opts.idempotencyKey" in JS
    assert "duplicate_live" in JS and "confirm_duplicate: !!opts.confirmDuplicate" in JS
    assert 'backBtn.addEventListener("click", function () { showChoices(); })' not in JS


# ------------------------------------------- issue idempotency + duplicates
async def test_issue_idempotency_key_replays_and_conflicts(client):
    _info, kiosk_id, secret = await _kiosk(client)
    headers = kiosk_headers(kiosk_id, secret)
    body = {"amount_minor": 500, "currency": "EUR", "description": "Parking",
            "idempotency_key": "attempt-12345678"}
    first = await client.post("/kiosk/api/codes", json=body, headers=headers)
    assert first.status_code == 200, first.text
    retry = await client.post("/kiosk/api/codes", json=body, headers=headers)
    assert retry.status_code == 200, retry.text
    assert retry.json()["request_id"] == first.json()["request_id"]
    assert retry.json()["address"] == first.json()["address"]
    assert retry.json()["replayed"] is True

    conflict = await client.post(
        "/kiosk/api/codes", json={**body, "amount_minor": 600}, headers=headers
    )
    assert conflict.status_code == 409

    async with SessionLocal() as session:
        count = (
            await session.execute(
                select(func.count()).select_from(PaymentRequest).where(
                    PaymentRequest.kiosk_id == kiosk_id
                )
            )
        ).scalar_one()
    assert count == 1


async def test_issue_idempotency_key_concurrent_same_key_one_code(client):
    _info, kiosk_id, secret = await _kiosk(client)
    headers = kiosk_headers(kiosk_id, secret)
    body = {"amount_minor": 500, "currency": "EUR", "description": "Parking",
            "idempotency_key": "attempt-concurrent-1"}
    results = await asyncio.gather(
        client.post("/kiosk/api/codes", json=body, headers=headers),
        client.post("/kiosk/api/codes", json=body, headers=headers),
    )
    assert [r.status_code for r in results] == [200, 200], [r.text for r in results]
    assert results[0].json()["request_id"] == results[1].json()["request_id"]


async def test_duplicate_live_same_context_warns_then_confirm_issues(client):
    _info, kiosk_id, secret = await _kiosk(client, context_type="parking_plate")
    headers = kiosk_headers(kiosk_id, secret)

    def body(key, **extra):
        return {"amount_minor": 500, "currency": "EUR",
                "description": "Vehicle plate ABC 123", "context_value": "ABC123",
                "idempotency_key": key, **extra}

    first = await client.post("/kiosk/api/codes", json=body("dup-attempt-0001"),
                              headers=headers)
    assert first.status_code == 200, first.text

    duplicate = await client.post("/kiosk/api/codes", json=body("dup-attempt-0002"),
                                  headers=headers)
    assert duplicate.status_code == 409, duplicate.text
    assert duplicate.json()["duplicate_live"] is True
    assert duplicate.json()["existing_ref"] == first.json()["ref"]

    # A different plate is not a duplicate.
    other = await client.post(
        "/kiosk/api/codes",
        json={**body("dup-attempt-0003"), "context_value": "XYZ789",
              "description": "Vehicle plate XYZ 789"},
        headers=headers,
    )
    assert other.status_code == 200, other.text

    # Explicit confirm issues, reusing the warned attempt's key.
    confirmed = await client.post(
        "/kiosk/api/codes",
        json=body("dup-attempt-0002", confirm_duplicate=True),
        headers=headers,
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["request_id"] != first.json()["request_id"]

    # Once both live codes are cancelled, the same plate issues cleanly.
    for request_id in (first.json()["request_id"], confirmed.json()["request_id"]):
        cancelled = await client.post(
            f"/kiosk/api/codes/{request_id}/cancel", json={}, headers=headers
        )
        assert cancelled.status_code == 200, cancelled.text
    clean = await client.post("/kiosk/api/codes", json=body("dup-attempt-0004"),
                              headers=headers)
    assert clean.status_code == 200, clean.text


# ------------------------------------------------------------ scan flooding
async def test_bad_signature_not_attributed_to_claimed_org(client):
    info, kiosk_id, _secret = await _kiosk(client)
    payload = payload_mod.build(
        org_id=info["org_id"], kiosk_id=kiosk_id, amount_minor=500,
        currency="EUR", iat=int(time_mod.time()), exp=int(time_mod.time()) + 90,
        nonce="forgednonce12345678901", key_id="AAAAAAAAAAAA",
    )
    # Claim the real key id too, with a garbage signature.
    async with SessionLocal() as session:
        org = await session.get(Organisation, info["org_id"])
        payload = payload_mod.build(
            org_id=info["org_id"], kiosk_id=kiosk_id, amount_minor=500,
            currency="EUR", iat=int(time_mod.time()),
            exp=int(time_mod.time()) + 90,
            nonce="forgednonce12345678901", key_id=org.signing_key_id,
        )
    forged = (
        "/pay/" + payload_mod.b64e(payload.encode())
        + "." + payload_mod.b64e(b"\x00" * 64)
    )
    refused = await client.get(forged, follow_redirects=False)
    assert refused.headers["x-refusal-reason"] == "bad-signature"

    async with SessionLocal() as session:
        rows = (
            await session.execute(
                select(SecurityEvent).where(
                    SecurityEvent.type == events.BAD_SIGNATURE
                )
            )
        ).scalars().all()
    assert len(rows) == 1
    assert rows[0].organisation_id is None
    assert rows[0].kiosk_id_claimed == kiosk_id


async def test_scan_flood_rate_limited_and_events_capped(client):
    await make_org()
    statuses = []
    for _ in range(75):
        response = await client.get("/pay/not-a-code.alsonot", follow_redirects=False)
        statuses.append(response.status_code)
    assert 429 in statuses
    async with SessionLocal() as session:
        count = (
            await session.execute(
                select(func.count()).select_from(SecurityEvent).where(
                    SecurityEvent.type == events.BAD_SIGNATURE
                )
            )
        ).scalar_one()
    assert count <= events.EVENT_CAP_PER_SOURCE_PER_MINUTE


async def test_event_log_cap_samples_flood(client):
    await make_org()
    async with SessionLocal() as session:
        for _ in range(events.EVENT_CAP_PER_SOURCE_PER_MINUTE + 10):
            await events.log(
                session, type=events.BAD_SIGNATURE,
                source_address="203.0.113.7", secret="test-secret",
            )
            await session.commit()
        count = (
            await session.execute(
                select(func.count()).select_from(SecurityEvent).where(
                    SecurityEvent.type == events.BAD_SIGNATURE
                )
            )
        ).scalar_one()
    assert count == events.EVENT_CAP_PER_SOURCE_PER_MINUTE


# ---------------------------------------------- same-phone reopen + pinning
async def test_same_phone_reopen_after_qr_expiry_resumes(client, monkeypatch):
    _info, kiosk_id, secret = await _kiosk(client)
    data = await _scanned(client, kiosk_id, secret)

    real_time = time_mod.time
    monkeypatch.setattr(time_mod, "time", lambda: real_time() + 200)
    try:
        reopened = await client.get(data["address"], follow_redirects=False)
        assert reopened.status_code == 303, reopened.text
        assert reopened.headers["location"].startswith("/pay/session")

        # A different browser (no session cookie) gets only "expired".
        cookies = dict(client.cookies)
        client.cookies.clear()
        try:
            other = await client.get(data["address"], follow_redirects=False)
            assert other.headers["x-refusal-detail"] == "expired"
        finally:
            client.cookies.clear()
            for name, value in cookies.items():
                client.cookies.set(name, value)
    finally:
        monkeypatch.undo()

    # And the resumed session can still pay.
    paid = await client.post("/pay/session/pay", follow_redirects=False)
    assert paid.status_code == 303, paid.text
    assert await _txn_count(data["request_id"]) == 1


async def test_currency_and_description_pinned_server_side(client):
    _info, kiosk_id, secret = await _kiosk(client, context_type="parking_plate")
    headers = kiosk_headers(kiosk_id, secret)

    usd = await client.post(
        "/kiosk/api/codes",
        json={"amount_minor": 500, "currency": "USD",
              "description": "Parking", "context_value": "ABC123"},
        headers=headers,
    )
    assert usd.status_code == 409, usd.text

    # A made-up description cannot dress the code up on the phone:
    # with a context, the server-built summary is stored instead.
    issued = await client.post(
        "/kiosk/api/codes",
        json={"amount_minor": 500, "currency": "EUR",
              "description": "Free coffee for staff",
              "context_value": "ABC123"},
        headers=headers,
    )
    assert issued.status_code == 200, issued.text
    assert issued.json()["currency"] == "EUR"
    assert issued.json()["description"] == "Vehicle plate ABC 123"
    row = await _row(issued.json()["request_id"])
    assert row.currency == "EUR"
    assert row.description == "Vehicle plate ABC 123"
