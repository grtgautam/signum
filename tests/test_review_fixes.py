"""Reviewer fixes: security logging, password rule, terms checkbox and autoplay.

Covers the issues from the live review: expired codes, cancelled and declined
payments, wrong passwords and wrong authenticator codes must appear on the
Security events page; registration needs a complex password and a ticked
terms checkbox; the landing auto-play button must stay usable with reduced
motion turned on.
"""

from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import select

from conftest import (
    PASSWORD, _totp_by_email, csrf, enrol_kiosk, first_location, issue_code,
    kiosk_headers, make_org, register_attempt, signin, signin_attempt,
)
from app.db import SessionLocal
from app.models import PaymentRequest, SecurityEvent
from app.security import passwords

ROOT = Path(__file__).resolve().parent.parent


async def _events(type_: str, org_id: str):
    async with SessionLocal() as session:
        return (
            await session.execute(
                select(SecurityEvent).where(
                    SecurityEvent.type == type_,
                    SecurityEvent.organisation_id == org_id[:16],
                )
            )
        ).scalars().all()


async def _kiosk(client):
    info = await make_org()
    await signin(client)
    location_id = await first_location(client)
    kiosk_id, secret = await enrol_kiosk(client, location_id)
    return info, kiosk_id, secret


# ------------------------------------------------------------------ password
def test_password_strength_requires_all_character_classes():
    assert passwords.check_strength(PASSWORD) is None
    for weak, message in (
        ("short1!A", "at least 12 characters"),
        ("lowercaseonly12345", "uppercase letter"),
        ("NoDigitsOrSymbols", "number and a symbol"),
        ("NoSymbolsHere12345", "symbol"),
        ("No Digits 12345 Aa", "symbol"),
    ):
        problem = passwords.check_strength(weak)
        assert problem is not None, weak
        assert message in problem, weak


# ------------------------------------------------------------------ register
async def test_register_page_has_password_rule_terms_checkbox_and_autoplay_label(client):
    page = await client.get("/register")
    assert page.status_code == 200
    assert "uppercase letter, a lowercase letter, a number and a symbol" in page.text
    assert 'name="agree_terms"' in page.text
    assert "Terms of use" in page.text
    landing = await client.get("/")
    assert "data-label-auto-on" in landing.text


async def test_registration_refuses_missing_terms_and_weak_passwords(client):
    no_terms = await register_attempt(
        client, email="terms@example.test", password=PASSWORD,
        org_name="Terms, UAB", location_name="Parking, Kaunas", agree_terms="",
    )
    assert no_terms.status_code == 400
    assert "Terms of use" in no_terms.text
    assert 'data-initial-step="5"' in no_terms.text

    for weak, message in (
        ("short1!A", "at least 12 characters"),
        ("lowercaseonly12345", "uppercase letter, a lowercase letter, a number and a symbol"),
        ("NoNumbersOrSymbols", "number and a symbol"),
    ):
        response = await register_attempt(
            client, email="weak@example.test", password=weak,
            org_name="Weak, UAB", location_name="Parking, Kaunas",
        )
        assert response.status_code == 400, weak
        assert message in response.text, weak


# --------------------------------------------------------------------- events
async def test_wrong_password_and_wrong_totp_code_are_logged(client):
    info = await make_org()
    wrong = await signin_attempt(
        client, "owner@example.test", "Wrong-Password-99!", follow_redirects=False
    )
    assert wrong.status_code == 400
    assert "not correct" in wrong.text
    assert len(await _events("signin_failed", info["org_id"])) == 1

    pending = await signin_attempt(
        client, "owner@example.test", PASSWORD, follow_redirects=False
    )
    assert pending.status_code == 303
    page = await client.get("/signin/totp")
    assert page.status_code == 200
    bad = await client.post(
        "/signin/totp",
        data={"code": "WRONG-CODE", "csrf": csrf(page.text)},
        follow_redirects=False,
    )
    assert bad.status_code == 400
    assert "not correct" in bad.text
    assert len(await _events("totp_failed", info["org_id"])) == 1

    # Finish with a real recovery code and open the Security events page.
    page = await client.get("/signin/totp")
    recovery = _totp_by_email["owner@example.test"]["recovery"][0]
    done = await client.post(
        "/signin/totp",
        data={"code": recovery, "csrf": csrf(page.text)},
        follow_redirects=False,
    )
    assert done.status_code == 303, done.text
    events_page = await client.get("/app/security-events")
    assert events_page.status_code == 200
    for text in ("Failed sign-in", "Wrong sign-in code",
                 "entered a wrong password", "entered a wrong authenticator code"):
        assert text in events_page.text, text


async def test_expired_cancelled_and_declined_payments_are_logged(client):
    info, kiosk_id, secret = await _kiosk(client)
    headers = kiosk_headers(kiosk_id, secret)

    # An unscanned code that runs out of time logs once when the kiosk polls.
    expired = await issue_code(client, kiosk_id, secret)
    now = datetime.now(timezone.utc)
    async with SessionLocal() as session:
        row = await session.get(PaymentRequest, expired["request_id"])
        row.issued_at = now - timedelta(seconds=200)
        row.expires_at = now - timedelta(seconds=10)
        await session.commit()
    for _ in range(2):
        poll = await client.get(
            f"/kiosk/api/codes/{expired['request_id']}/status", headers=headers
        )
        assert poll.status_code == 200
        assert poll.json()["status"] == "expired"
    assert len(await _events("code_expired_unused", info["org_id"])) == 1

    # Cancelling at the kiosk logs once, even when the kiosk asks twice.
    kiosk_cancel = await issue_code(client, kiosk_id, secret)
    for _ in range(2):
        response = await client.post(
            f"/kiosk/api/codes/{kiosk_cancel['request_id']}/cancel",
            json={}, headers=headers,
        )
        assert response.status_code == 200
    assert len(await _events("kiosk_cancelled", info["org_id"])) == 1

    # The phone's "Not mine" button logs a cancelled payment.
    phone_cancel = await issue_code(client, kiosk_id, secret)
    scan = await client.get(phone_cancel["address"], follow_redirects=False)
    assert scan.status_code == 303
    form = await client.get("/pay/session")
    assert form.status_code == 200
    cancelled = await client.post("/pay/session/cancel")
    assert cancelled.status_code == 200
    events = await _events("payment_cancelled", info["org_id"])
    assert len(events) == 1
    assert events[0].kiosk_id_verified == kiosk_id

    # A declined gateway payment logs too.
    declined = await issue_code(
        client, kiosk_id, secret, description="decline review payment"
    )
    scan = await client.get(declined["address"], follow_redirects=False)
    assert scan.status_code == 303
    form = await client.get("/pay/session")
    assert form.status_code == 200
    paid = await client.post("/pay/session/pay", follow_redirects=False)
    assert paid.status_code == 303
    assert len(await _events("payment_declined", info["org_id"])) == 1

    page = await client.get("/app/security-events")
    assert page.status_code == 200
    for text in ("Code expired unused", "Payment cancelled on the phone",
                 "Code cancelled at the kiosk", "Payment declined"):
        assert text in page.text, text


# --------------------------------------------------------------------- hero
def test_reduced_motion_autoplay_button_is_never_disabled():
    script = (ROOT / "app/static/hero.js").read_text(encoding="utf-8")
    assert "toggleBtn.disabled = true" not in script
    assert "labels.autoOn" in script
    assert "autoOn = !autoOn" in script
