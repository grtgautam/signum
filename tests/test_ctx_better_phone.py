"""Phone pay surface: check-first layout, "This is not mine" cancel,
split refusal copy, the real session countdown, declined detail and the
receipt save/share actions.

The cancel endpoint is authorised exactly like paying: only the browser
holding the payment-session cookie for that code can kill it. A second
device, a forged cookie and a cross-site post change nothing and learn
nothing.
"""

import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
from sqlalchemy import func, select, update

from conftest import (
    BASE, csrf, enrol_kiosk, first_location, issue_code, kiosk_headers,
    make_org, signin,
)

from app.main import app
from app.models import PaymentRequest, Transaction
from app.services import payments


def another_phone() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE)


async def setup_kiosk(client, context_type=None, context_label=""):
    await make_org()
    await signin(client)
    location_id = await first_location(client)
    kiosk_id, secret = await enrol_kiosk(client, location_id)
    if context_type:
        await save_context(client, kiosk_id, context_type, context_label)
    return kiosk_id, secret


async def save_context(client, kiosk_id, context_type, context_label=""):
    page = await client.get("/app/locations")
    response = await client.post(
        f"/app/kiosks/{kiosk_id}/settings",
        data={
            "csrf": csrf(page.text), "amount_mode": "customer",
            "context_type": context_type, "context_label": context_label,
        },
    )
    assert response.status_code == 303, response.text


async def issue_context(client, kiosk_id, secret, context_value,
                        amount_minor=500, description="Parking, 1 hour"):
    response = await client.post(
        "/kiosk/api/codes",
        json={
            "amount_minor": amount_minor, "currency": "EUR",
            "description": description, "context_value": context_value,
        },
        headers=kiosk_headers(kiosk_id, secret),
    )
    assert response.status_code == 200, response.text
    return response.json()


async def stored(db, request_id):
    db.expire_all()
    return await db.get(PaymentRequest, request_id)


async def transaction_count(db, request_id):
    return (
        await db.execute(
            select(func.count()).select_from(Transaction).where(
                Transaction.payment_request_id == request_id
            )
        )
    ).scalar_one()


async def scan(client, address):
    opened = await client.get(address, follow_redirects=False)
    assert opened.status_code == 303, opened.text
    form = await client.get("/pay/session")
    assert form.status_code == 200, form.text
    return form


# ------------------------------------------------------------------ layout
async def test_check_first_layout_plate(client):
    kiosk_id, secret = await setup_kiosk(client, "parking_plate")
    data = await issue_context(client, kiosk_id, secret, "abc 123")
    form = await scan(client, data["address"])
    text = form.text

    # Check first, in order: heading, payee, place, amount, context
    # question, one verified line, Pay (repeating the amount), cancel,
    # and only then the advisory browser check. No pipeline above it.
    markers = [
        "Paying to",
        "Evertas, UAB, Parking, Kaunas",
        "pay-amount-huge",
        "Vehicle plate",
        "pay-plate-value",
        "ABC 123",
        "Is this your car?",
        "✓ Server verified this code",
        "How to check",
        "Browser check (advisory)",
        "Pay 5.00 EUR (simulated)",
        'id="cancelbutton"',
    ]
    positions = [text.index(marker) for marker in markers]
    assert positions == sorted(positions), markers
    assert "step-pipeline" not in text
    assert "5.00 EUR" in text
    # No logo set: initials stand in so the payee is still recognisable.
    assert "payee-initials" in text
    assert 'action="/pay/session/cancel"' in text
    assert "/static/pay.css" in text and "/static/pay.js" in text


async def test_context_question_order_table_and_custom(client):
    kiosk_id, secret = await setup_kiosk(client, "order_number")
    cases = [
        ("order_number", "", "0042", "Order number", "0042", "Is this your order?"),
        ("table", "", "7", "Table number", "7", "Is this your table?"),
        ("custom", "Locker number", "A-12", "Locker number", "A-12", "Is this yours?"),
    ]
    for context_type, label, value, shown_label, shown_value, question in cases:
        await save_context(client, kiosk_id, context_type, label)
        data = await issue_context(
            client, kiosk_id, secret, value, description="Coffee"
        )
        async with another_phone() as phone:
            form = await scan(phone, data["address"])
        assert shown_label in form.text
        assert shown_value in form.text
        assert question in form.text
        assert "Not mine" in form.text
        assert "This is not mine" not in form.text


# ------------------------------------------------------------------ cancel
async def test_cancel_kills_session_kiosk_reacts_and_no_money(client, db):
    kiosk_id, secret = await setup_kiosk(client, "parking_plate")
    data = await issue_context(client, kiosk_id, secret, "ABC123")
    await scan(client, data["address"])

    cancelled = await client.post("/pay/session/cancel")
    assert cancelled.status_code == 200, cancelled.text
    assert "Payment cancelled." in cancelled.text
    assert "No money was taken." in cancelled.text
    assert "ABC 123" in cancelled.text
    assert cancelled.headers["X-Refusal-Detail"] == "cancelled"

    row = await stored(db, data["request_id"])
    assert row.status == "expired"  # the state the kiosk screen reacts to
    assert row.scanned_at is not None
    assert row.session_expires_at <= datetime.now(timezone.utc)
    assert await transaction_count(db, data["request_id"]) == 0

    # The kiosk poll reports cancelled distinctly (not plain expired, so
    # the screen offers no Try again with the wrong plate), and it no
    # longer hands the plate back to the screen.
    status = await client.get(
        f"/kiosk/api/codes/{data['request_id']}/status",
        headers=kiosk_headers(kiosk_id, secret),
    )
    assert status.json()["status"] == "cancelled"
    assert status.json()["context_display"] is None
    assert status.json()["context_value"] is None

    # Reuse is refused everywhere, with the cancelled answer, and the
    # refusal for a copied code does not leak the plate.
    pay_again = await client.post("/pay/session/pay")
    assert "Payment cancelled." in pay_again.text
    session_again = await client.get("/pay/session")
    assert "Payment cancelled." in session_again.text
    async with another_phone() as phone:
        reopened = await phone.get(data["address"])
    assert reopened.headers["X-Refusal-Detail"] == "cancelled"
    assert "This payment was cancelled." in reopened.text
    assert "ABC 123" not in reopened.text
    assert await transaction_count(db, data["request_id"]) == 0


async def test_cancel_is_idempotent_for_the_holder(client, db):
    kiosk_id, secret = await setup_kiosk(client, "parking_plate")
    data = await issue_context(client, kiosk_id, secret, "ABC123")
    await scan(client, data["address"])

    # The session cookie is scoped to /pay, so repeats use that path.
    for path in ("/pay/session/cancel",) * 3:
        response = await client.post(path)
        assert response.status_code == 200, response.text
        assert "Payment cancelled." in response.text
    row = await stored(db, data["request_id"])
    assert row.status == "expired"
    assert await transaction_count(db, data["request_id"]) == 0


async def test_second_device_and_cross_site_cannot_cancel(client, db):
    kiosk_id, secret = await setup_kiosk(client, "parking_plate")
    data = await issue_context(client, kiosk_id, secret, "ABC123")
    await scan(client, data["address"])

    async with another_phone() as phone:
        no_cookie = await phone.post("/pay/session/cancel")
        forged = await phone.post(
            "/pay/session/cancel",
            headers={"Cookie": "psess=forged-session-token-value"},
        )
    assert no_cookie.status_code == 400
    assert forged.status_code == 400
    assert "ABC 123" not in no_cookie.text
    assert "ABC 123" not in forged.text

    # Even the holder's browser cannot be made to cancel or pay cross-site.
    cross_site = await client.post(
        "/pay/session/cancel", headers={"Origin": "https://evil.example"}
    )
    assert cross_site.status_code == 400
    cross_site_pay = await client.post(
        "/pay/session/pay", headers={"Origin": "https://evil.example"}
    )
    assert cross_site_pay.status_code == 400

    row = await stored(db, data["request_id"])
    assert row.status == "scanned"
    assert await transaction_count(db, data["request_id"]) == 0

    # The holder still can.
    cancelled = await client.post("/pay/session/cancel")
    assert cancelled.status_code == 200
    assert (await stored(db, data["request_id"])).status == "expired"


async def test_cancel_after_payment_and_while_paying_refused(client, db):
    kiosk_id, secret = await setup_kiosk(client, "parking_plate")
    data = await issue_context(client, kiosk_id, secret, "ABC123")
    await scan(client, data["address"])
    holder_cookie = client.cookies.get("psess")
    assert holder_cookie

    paid = await client.post("/pay/session/pay", follow_redirects=False)
    assert paid.status_code == 303
    # Replay the old session cookie: already paid, nothing changes.
    async with another_phone() as phone:
        response = await phone.post(
            "/pay/session/cancel",
            headers={"Cookie": f"psess={holder_cookie}"},
        )
    assert response.headers["X-Refusal-Detail"] == "already-paid"
    assert "already paid" in response.text
    assert (await stored(db, data["request_id"])).status == "paid"
    assert await transaction_count(db, data["request_id"]) == 1

    # A payment that has claimed the row cannot be cancelled under it.
    second = await issue_context(client, kiosk_id, secret, "XYZ789")
    async with another_phone() as phone:
        await scan(phone, second["address"])
        await db.execute(
            update(PaymentRequest)
            .where(PaymentRequest.id == second["request_id"])
            .values(status="paying")
        )
        await db.commit()
        response = await phone.post("/pay/session/cancel")
    assert response.headers["X-Refusal-Detail"] == "already-started"
    assert "already started" in response.text
    assert (await stored(db, second["request_id"])).status == "paying"
    assert await transaction_count(db, second["request_id"]) == 0


# ------------------------------------------------------------------ refusals
async def test_refusal_expired(client, monkeypatch):
    kiosk_id, secret = await setup_kiosk(client)
    data = await issue_code(client, kiosk_id, secret)

    real_time = time.time()

    class Clock:
        @staticmethod
        def time() -> float:
            return real_time + 200

    monkeypatch.setattr(payments, "time", Clock)
    response = await client.get(data["address"])
    assert response.headers["X-Refusal-Reason"] == "expired"
    assert response.headers["X-Refusal-Detail"] == "expired"
    assert "The code has expired." in response.text
    assert "A code lasts 90 seconds." in response.text


async def test_refusal_second_phone(client):
    kiosk_id, secret = await setup_kiosk(client, "parking_plate")
    data = await issue_context(client, kiosk_id, secret, "ABC123")
    await scan(client, data["address"])

    async with another_phone() as phone:
        response = await phone.get(data["address"])
    assert response.headers["X-Refusal-Reason"] == "used"
    assert response.headers["X-Refusal-Detail"] == "second-phone"
    assert "It is open on another phone." in response.text
    assert "ABC 123" not in response.text
    assert "<form" not in response.text


async def test_refusal_already_paid(client):
    kiosk_id, secret = await setup_kiosk(client, "parking_plate")
    data = await issue_context(client, kiosk_id, secret, "ABC123")
    await scan(client, data["address"])
    paid = await client.post("/pay/session/pay", follow_redirects=False)
    assert paid.status_code == 303

    async with another_phone() as phone:
        response = await phone.get(data["address"])
    assert response.headers["X-Refusal-Detail"] == "already-paid"
    assert "This payment is already paid." in response.text
    assert "Nothing more will be charged." in response.text
    assert "ABC 123" not in response.text


async def test_refusal_session_timeout(client, db):
    kiosk_id, secret = await setup_kiosk(client, "parking_plate")
    data = await issue_context(client, kiosk_id, secret, "ABC123")
    await scan(client, data["address"])
    await db.execute(
        update(PaymentRequest)
        .where(PaymentRequest.id == data["request_id"])
        .values(session_expires_at=datetime.now(timezone.utc) - timedelta(seconds=10))
    )
    await db.commit()

    for response in (
        await client.get("/pay/session"),
        await client.post("/pay/session/pay"),
        await client.post("/pay/session/cancel"),
        await client.get(data["address"]),
    ):
        assert response.headers["X-Refusal-Detail"] == "session-timeout", response.text
        assert "Your payment session has timed out." in response.text
        assert "No money was taken." in response.text
    assert await transaction_count(db, data["request_id"]) == 0


# ------------------------------------------------------------------ countdown
async def test_countdown_uses_real_server_session_expiry(client, db):
    kiosk_id, secret = await setup_kiosk(client, "parking_plate")
    data = await issue_context(client, kiosk_id, secret, "ABC123")
    await scan(client, data["address"])

    expires_at = datetime.now(timezone.utc) + timedelta(seconds=42)
    await db.execute(
        update(PaymentRequest)
        .where(PaymentRequest.id == data["request_id"])
        .values(session_expires_at=expires_at)
    )
    await db.commit()

    for _ in range(2):  # a reload must not restart the countdown
        form = await client.get("/pay/session")
        assert form.status_code == 200
        seconds = int(re.search(r'id="countdown" data-seconds="(\d+)"', form.text).group(1))
        assert 35 <= seconds <= 42
        assert "5:00" not in form.text
        shown_expiry = re.search(
            r'data-session-expires-at="([^"]+)"', form.text
        ).group(1)
        assert datetime.fromisoformat(shown_expiry) == expires_at
        assert re.search(r'id="countdown"[^>]*>0:4\d<', form.text)
        assert 'id="paybutton" disabled' not in form.text

    # At zero the controls die with the session (pay.js), and a failed
    # browser check blocks Pay instead of contradicting it.
    pay_js = Path("app/static/pay.js").read_text(encoding="utf-8")
    assert "data-seconds" in pay_js
    assert "lockControls" in pay_js and "Time is up." in pay_js
    assert 'button.disabled = true' in pay_js
    verify_js = Path("app/static/pay_verify.js").read_text(encoding="utf-8")
    assert "data-browser-blocked" in verify_js


# ------------------------------------------------------------------ receipt
async def test_receipt_save_share_plate_warning_time_and_place(client, db):
    kiosk_id, secret = await setup_kiosk(client, "parking_plate")
    data = await issue_context(client, kiosk_id, secret, "ABC123")
    await scan(client, data["address"])
    paid = await client.post("/pay/session/pay", follow_redirects=False)
    assert paid.status_code == 303
    receipt_url = paid.headers["location"]

    # Payment time is when the transaction happened, not when the code
    # was issued: move the two apart and reload the receipt.
    paid_at = datetime.now(timezone.utc) - timedelta(days=1, hours=2)
    await db.execute(
        update(Transaction)
        .where(Transaction.payment_request_id == data["request_id"])
        .values(created_at=paid_at)
    )
    await db.execute(
        update(PaymentRequest)
        .where(PaymentRequest.id == data["request_id"])
        .values(created_at=paid_at - timedelta(days=3))
    )
    await db.commit()

    receipt = await client.get(receipt_url)
    assert receipt.status_code == 200, receipt.text
    text = receipt.text
    assert "Payment received" in text
    assert "Save / print receipt" in text and "data-print" in text
    assert "Share receipt" in text and "data-share" in text
    assert "Sharing sends your vehicle plate ABC 123 too." in text
    assert "Parking, Kaunas" in text and "Kiosk 2" in text
    assert "Check the kiosk screen shows" in text
    assert "Vehicle plate: ABC 123" in text
    assert "receipt link stops working in about" in text
    from zoneinfo import ZoneInfo
    expected_time = paid_at.astimezone(ZoneInfo("Europe/Vilnius")).strftime(
        "%d %b %Y, %H:%M:%S"
    )
    assert f"Payment time</dt><dd>{expected_time}</dd>" in text
    # The shared text must never carry the receipt token link.
    share_text = re.search(r'data-share-text="([^"]+)"', text).group(1)
    assert "ABC 123" in share_text and "5.00 EUR" in share_text
    assert "/pay/result" not in share_text and "t=" not in share_text


async def test_declined_detail_and_new_code_guidance(client, db):
    kiosk_id, secret = await setup_kiosk(client, "parking_plate")
    data = await issue_context(
        client, kiosk_id, secret, "ABC123", description="decline test payment"
    )
    await scan(client, data["address"])
    paid = await client.post("/pay/session/pay", follow_redirects=False)
    assert paid.status_code == 303

    declined = await client.get(paid.headers["location"])
    assert declined.status_code == 200, declined.text
    text = declined.text
    assert "Your payment was declined." in text
    assert "5.00 EUR" in text and "Evertas, UAB" in text
    assert "Parking, Kaunas" in text and "Kiosk 2" in text
    assert "ABC 123" in text
    row = await stored(db, data["request_id"])
    assert row.ref in text
    transaction = (
        await db.execute(
            select(Transaction).where(
                Transaction.payment_request_id == data["request_id"]
            )
        )
    ).scalar_one()
    assert transaction.reference in text
    assert "No money has left your account" in text
    assert "go back to the kiosk screen and get a new code." in text
    assert "Do not reuse this code." in text

    # And a copied code afterwards says declined, not a vague "used".
    async with another_phone() as phone:
        reopened = await phone.get(data["address"])
    assert reopened.headers["X-Refusal-Detail"] == "already-declined"
    assert "The payment was declined." in reopened.text
    assert "ABC 123" not in reopened.text


async def test_cancelled_holder_detail_is_bounded_by_grace_window(client, db):
    """The detailed cancelled page does not stay readable forever.

    Within the grace window the holder sees the cancelled page with the
    plate; after it, the same cookie gets only the plain expired answer
    with no plate, amount or organisation.
    """
    kiosk_id, secret = await setup_kiosk(client, "parking_plate")
    data = await issue_context(client, kiosk_id, secret, "ABC123")
    await scan(client, data["address"])
    cancelled = await client.post("/pay/session/cancel")
    assert cancelled.status_code == 200
    assert "Payment cancelled." in cancelled.text
    assert "ABC 123" in cancelled.text

    # Still inside the window: repeat views keep the cancelled detail.
    again = await client.get("/pay/session")
    assert again.headers["X-Refusal-Detail"] == "cancelled"
    assert "ABC 123" in again.text

    # Move the cancel moment past the grace window.
    await db.execute(
        update(PaymentRequest)
        .where(PaymentRequest.id == data["request_id"])
        .values(
            cancelled_at=datetime.now(timezone.utc)
            - timedelta(seconds=payments.CANCELLED_HOLDER_GRACE_SECONDS + 60),
            session_expires_at=datetime.now(timezone.utc)
            - timedelta(seconds=payments.CANCELLED_HOLDER_GRACE_SECONDS + 60),
        )
    )
    await db.commit()

    for response in (
        await client.get("/pay/session"),
        await client.post("/pay/session/pay"),
        await client.post("/pay/session/cancel"),
    ):
        assert response.headers["X-Refusal-Detail"] == "expired", response.text
        assert "ABC 123" not in response.text
        assert "5.00" not in response.text
        assert "Evertas" not in response.text
    assert await transaction_count(db, data["request_id"]) == 0


async def test_pay_with_origin_null_scanner_webview_and_reuse_refused(client, db):
    """Phone QR-scanner webviews may send Origin: null on the same-site
    pay post. That must pay, not answer "code not recognised"."""
    kiosk_id, secret = await setup_kiosk(client, "parking_plate")
    data = await issue_context(client, kiosk_id, secret, "ABC123")
    await scan(client, data["address"])
    paid = await client.post(
        "/pay/session/pay", headers={"Origin": "null"}, follow_redirects=False
    )
    assert paid.status_code == 303, paid.text
    assert (await stored(db, data["request_id"])).status == "paid"
    assert await transaction_count(db, data["request_id"]) == 1
    async with another_phone() as phone:
        reopened = await phone.get(data["address"])
    assert reopened.headers["X-Refusal-Detail"] == "already-paid"


async def test_pay_behind_tunnel_forwarded_host_and_cross_site_blocked(client, db):
    """Tunnel hostname in Origin + X-Forwarded-Host pays even if Host was
    rewritten; a real cross-site post is still refused."""
    kiosk_id, secret = await setup_kiosk(client, "parking_plate")
    data = await issue_context(client, kiosk_id, secret, "ABC123")
    await scan(client, data["address"])
    blocked = await client.post(
        "/pay/session/pay",
        headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"},
    )
    assert blocked.status_code == 400
    paid = await client.post(
        "/pay/session/pay",
        headers={
            "Origin": "https://tunnel.example",
            "X-Forwarded-Host": "tunnel.example",
        },
        follow_redirects=False,
    )
    assert paid.status_code == 303, paid.text
    assert (await stored(db, data["request_id"])).status == "paid"
