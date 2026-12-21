"""Payment matching: location-scoped duplicates, staff search context,
split-bill / not-verified / look-alike wording, cafe and library help."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import select, update

from conftest import csrf, enrol_kiosk, first_location, kiosk_headers, make_org, signin

from app.db import SessionLocal
from app.ids import new_id
from app.models import Kiosk, Location, Organisation, PaymentRequest, Transaction

ROOT = Path(__file__).resolve().parent.parent


async def _seed_payment(org_id, key_id, kiosk_id, *, amount=500):
    now = datetime.now(timezone.utc)
    row = PaymentRequest(
        id=new_id(), organisation_id=org_id, kiosk_id=kiosk_id,
        ref=new_id(), amount_minor=amount, currency="EUR",
        nonce=new_id() + new_id(), key_id=key_id,
        issued_at=now, expires_at=now + timedelta(seconds=90),
        status="paid", context_type="parking_plate",
        context_label="Vehicle plate", context_value="ABC123",
    )
    async with SessionLocal() as session:
        session.add(row)
        await session.flush()
        session.add(Transaction(
            id=new_id(), payment_request_id=row.id, reference=new_id(),
            status="approved", amount_minor=amount, created_at=now,
        ))
        await session.commit()
    return row.id


async def _setup_two_locations(client):
    info = await make_org()
    await signin(client)
    location_one = await first_location(client)
    async with SessionLocal() as session:
        org = await session.get(Organisation, info["org_id"])
        other = Location(
            id=new_id(), organisation_id=info["org_id"], name="Parking, Vilnius"
        )
        session.add(other)
        await session.commit()
        key_id, location_two = org.signing_key_id, other.id
    kiosk_one, secret_one = await enrol_kiosk(client, location_one, "Gate one")
    kiosk_two, secret_two = await enrol_kiosk(client, location_two, "Gate two")
    async with SessionLocal() as session:
        await session.execute(
            update(Kiosk).where(Kiosk.id.in_([kiosk_one, kiosk_two])).values(
                context_type="parking_plate", context_label="Vehicle plate"
            )
        )
        await session.commit()
    return info, key_id, (kiosk_one, secret_one), (kiosk_two, secret_two)


async def test_duplicate_warning_is_location_scoped(client):
    info, key_id, (kiosk_one, _), (kiosk_two, _) = await _setup_two_locations(client)
    # Same plate, same amount, today -- but at two locations: no warning.
    await _seed_payment(info["org_id"], key_id, kiosk_one)
    await _seed_payment(info["org_id"], key_id, kiosk_two)
    page = await client.get("/app/transactions")
    assert "Possible duplicate" not in page.text

    # A second one at the first location warns, naming that location.
    await _seed_payment(info["org_id"], key_id, kiosk_one)
    page = await client.get("/app/transactions")
    assert "Possible duplicate today at Parking, Kaunas: 2 approved payments" in page.text
    assert "splitting one bill" in page.text


async def test_staff_search_shows_today_location_kiosk_time_and_warnings(client):
    info, key_id, (kiosk_one, _), _ = await _setup_two_locations(client)
    await _seed_payment(info["org_id"], key_id, kiosk_one)
    page = await client.get("/app/transactions")
    result = await client.post(
        "/app/transactions",
        data={"q": "abc 123", "context_type": "parking_plate",
              "csrf": csrf(page.text)},
    )
    assert result.status_code == 200
    assert "Today" in result.text
    assert "Parking, Kaunas" in result.text
    assert "Gate one" in result.text
    assert "entered on the kiosk, not verified" in result.text
    assert "letter O against number 0" in result.text
    assert "letter I against number 1" in result.text
    for href in ('href="/safety"', 'href="/privacy"', 'href="/faq"'):
        assert href in result.text


async def test_live_duplicate_other_location_issues_same_location_warns(client):
    _info, _key, (kiosk_one, secret_one), (kiosk_two, secret_two) = (
        await _setup_two_locations(client)
    )

    def body(key):
        return {"amount_minor": 500, "currency": "EUR",
                "description": "Vehicle plate ABC 123",
                "context_value": "ABC123", "idempotency_key": key}

    first = await client.post(
        "/kiosk/api/codes", json=body("match-attempt-0001"),
        headers=kiosk_headers(kiosk_one, secret_one),
    )
    assert first.status_code == 200, first.text
    # Same plate live at another location is a different payment.
    other = await client.post(
        "/kiosk/api/codes", json=body("match-attempt-0002"),
        headers=kiosk_headers(kiosk_two, secret_two),
    )
    assert other.status_code == 200, other.text
    # Same plate live again at the first location still warns.
    duplicate = await client.post(
        "/kiosk/api/codes", json=body("match-attempt-0003"),
        headers=kiosk_headers(kiosk_one, secret_one),
    )
    assert duplicate.status_code == 409, duplicate.text
    assert duplicate.json()["duplicate_live"] is True


def test_matching_wording_in_kiosk_and_settings():
    kiosk_js = (ROOT / "app/static/kiosk.js").read_text()
    assert "letter O is not number 0, letter I is not number 1" in kiosk_js
    assert "raidė O nėra skaičius 0" in kiosk_js
    assert "splitting the bill" in kiosk_js
    assert "at this location" in kiosk_js

    fields = (ROOT / "app/templates/dash/_kiosk_fields.html").read_text()
    assert "Cafe till guidance" in fields
    assert "one number per order" in fields
    assert "short print job code" in fields
    assert "never a name, email or library card number" in fields
    assert "entered on the kiosk, not verified" in fields
    assert "Split bills" in fields

    settings_js = (ROOT / "app/static/kiosk_settings.js").read_text()
    assert "kind === type" in settings_js


def test_staff_search_mobile_big_result_keyboard_css():
    css = (ROOT / "app/static/app.css").read_text()
    assert ".txn-split .dash-side { order: -1; }" in css
    assert "font-size: 16px; min-block-size: 52px" in css
    assert ".txn-split .table td.num { font-size: 1.3rem" in css
    html = (ROOT / "app/templates/dash/transactions.html").read_text()
    assert 'class="dash-split txn-split"' in html
    assert 'enterkeyhint="search"' in html
