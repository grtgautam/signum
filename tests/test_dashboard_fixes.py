"""Dashboard truthfulness fixes: numbers, CSV safety, plain events,
onboarding and enabling a disabled kiosk again."""

import csv
import io
import re
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from conftest import (
    PASSWORD, csrf, enrol_kiosk, first_location, issue_code, make_org, signin,
)

from app.db import SessionLocal
from app.ids import new_id
from app.models import (
    AuditLog, Kiosk, Location, Membership, Organisation, PaymentRequest,
    SecurityEvent, Transaction, User,
)
from app.routes import dash as dash_routes
from app.security import passwords
from app.services import events


async def _org_rows(org_id):
    async with SessionLocal() as session:
        org = await session.get(Organisation, org_id)
        location = (
            await session.execute(
                select(Location).where(Location.organisation_id == org_id)
            )
        ).scalars().first()
        return org.signing_key_id, location.id


async def _seed_kiosk(org_id, location_id, name, status="active"):
    kiosk = Kiosk(
        id=new_id(), location_id=location_id, organisation_id=org_id, name=name,
        secret_hash=b"x" * 32, status=status,
        revoked_at=datetime.now(timezone.utc) if status == "revoked" else None,
    )
    async with SessionLocal() as session:
        session.add(kiosk)
        await session.commit()
    return kiosk.id


async def _seed_transaction(org_id, key_id, kiosk_id, *, amount=500,
                            currency="EUR", status="approved", when=None):
    when = when or datetime.now(timezone.utc)
    request_row = PaymentRequest(
        id=new_id(), organisation_id=org_id, kiosk_id=kiosk_id, ref=new_id(),
        amount_minor=amount, currency=currency, nonce=new_id() + new_id(),
        key_id=key_id, issued_at=when, expires_at=when + timedelta(seconds=90),
        status="paid" if status == "approved" else "declined",
    )
    transaction = Transaction(
        id=new_id(), payment_request_id=request_row.id, reference=new_id(),
        status=status, amount_minor=amount, created_at=when,
    )
    async with SessionLocal() as session:
        session.add_all([request_row, transaction])
        await session.commit()
    return request_row.id


async def _seed_event(org_id, kiosk_id, type_):
    async with SessionLocal() as session:
        session.add(SecurityEvent(
            id=new_id(), organisation_id=org_id, kiosk_id_verified=kiosk_id,
            type=type_, created_at=datetime.now(timezone.utc),
        ))
        await session.commit()


def _kpi_value(html, label):
    match = re.search(
        rf'<p class="kpi-label">{re.escape(label)}</p>\s*'
        rf'<p class="kpi-value">([^<]+)</p>', html,
    )
    assert match, label
    return match.group(1).strip()


# --------------------------------------------------------------- 1. numbers
async def test_overview_numbers_are_true(client):
    org = await make_org()
    await signin(client)
    key_id, location_id = await _org_rows(org["org_id"])
    active = await _seed_kiosk(org["org_id"], location_id, "Active one")
    await _seed_kiosk(org["org_id"], location_id, "Disabled one", "disabled")
    await _seed_kiosk(org["org_id"], location_id, "Revoked one", "revoked")

    await _seed_transaction(org["org_id"], key_id, active, amount=500)
    # A dollar approval must not be added into a euro total.
    await _seed_transaction(org["org_id"], key_id, active, amount=10000,
                            currency="USD")
    await _seed_transaction(org["org_id"], key_id, active, amount=700,
                            status="declined")
    # Security events are not payment attempts and stay out of the rate.
    for _ in range(3):
        await _seed_event(org["org_id"], active, events.BAD_SIGNATURE)

    page = await client.get("/app")
    assert page.status_code == 200
    assert _kpi_value(page.text, "Needs attention") == "1"
    assert "not connected yet" in page.text.lower()
    # 2 approved of 3 payments today, not 2 of 2 + 3 security events.
    assert _kpi_value(page.text, "Payments today") == "2 approved · 1 declined"
    assert "Gateway answers today" not in page.text
    assert _kpi_value(page.text, "Security events today") == "3"
    assert "Not counted as payments" in page.text
    assert _kpi_value(page.text, "Amount today") == "€5.00"
    assert page.text.lower().count("simulated") <= 2
    assert "Amount (simulated)" not in page.text
    # A kiosk and a paid payment exist, so no onboarding checklist.
    assert "Getting started" not in page.text


async def test_dashboard_pages_do_not_repeat_simulated_wording(client):
    org = await make_org()
    await signin(client)
    key_id, location_id = await _org_rows(org["org_id"])
    kiosk_id = await _seed_kiosk(org["org_id"], location_id, "Till")
    request_id = await _seed_transaction(org["org_id"], key_id, kiosk_id)

    for path in ("/app/transactions", f"/app/transactions/{request_id}",
                 f"/app/kiosks/{kiosk_id}"):
        page = await client.get(path)
        assert page.status_code == 200, path
        # At most one short label per page plus the global footer line.
        assert page.text.lower().count("simulated") <= 2, path
        assert "no real money" not in page.text.lower(), path


# ------------------------------------------------------------------ 2. CSV
@pytest.mark.parametrize("value", [
    "=2+2", "+2+2", "-2+2", "@SUM(A1)", "\t=2+2", "\r=2+2", " =2+2",
])
def test_csv_safe_prefixes_formula_cells(value):
    assert dash_routes._csv_safe(value) == "'" + value


@pytest.mark.parametrize("value", ["Kiosk 2", "Parking, Kaunas", "", "5.00"])
def test_csv_safe_leaves_plain_cells_alone(value):
    assert dash_routes._csv_safe(value) == value


async def test_csv_export_escapes_names_audits_and_warns(client):
    org = await make_org(location_name="=2+2")
    await signin(client)
    key_id, location_id = await _org_rows(org["org_id"])
    kiosk_id = await _seed_kiosk(org["org_id"], location_id, "@SUM(A1)")
    await _seed_transaction(org["org_id"], key_id, kiosk_id)

    page = await client.get("/app/transactions")
    assert "Warning:" in page.text
    assert "keep it private" in page.text
    assert str(dash_routes.MAX_EXPORT_ROWS) in page.text
    assert dash_routes.MAX_EXPORT_ROWS == 5000

    response = await client.post(
        "/app/transactions/export", data={"csrf": csrf(page.text)}
    )
    assert response.status_code == 200
    assert response.headers["x-signum-export-rows"] == "1"
    assert response.headers["x-signum-export-truncated"] == "false"
    rows = list(csv.reader(io.StringIO(response.text)))
    assert rows[1][4] == "'=2+2"      # location
    assert rows[1][5] == "'@SUM(A1)"   # kiosk

    async with SessionLocal() as session:
        audit_rows = (
            await session.execute(
                select(AuditLog).where(AuditLog.action == "transactions.exported")
            )
        ).scalars().all()
    assert len(audit_rows) == 1
    assert audit_rows[0].organisation_id == org["org_id"]
    assert audit_rows[0].actor_user_id == org["user_id"]
    assert "1 rows" in audit_rows[0].target


async def test_csv_export_caps_rows_and_flags_truncation(client, monkeypatch):
    org = await make_org()
    await signin(client)
    key_id, location_id = await _org_rows(org["org_id"])
    kiosk_id = await _seed_kiosk(org["org_id"], location_id, "Till")
    for _ in range(3):
        await _seed_transaction(org["org_id"], key_id, kiosk_id)
    monkeypatch.setattr(dash_routes, "MAX_EXPORT_ROWS", 2)

    page = await client.get("/app/transactions")
    response = await client.post(
        "/app/transactions/export", data={"csrf": csrf(page.text)}
    )
    assert response.status_code == 200
    assert response.headers["x-signum-export-rows"] == "2"
    assert response.headers["x-signum-export-truncated"] == "true"
    rows = list(csv.reader(io.StringIO(response.text)))
    assert len(rows) == 3  # header + the capped 2

    async with SessionLocal() as session:
        audit_rows = (
            await session.execute(
                select(AuditLog).where(AuditLog.action == "transactions.exported")
            )
        ).scalars().all()
    assert len(audit_rows) == 1
    assert "truncated at 2" in audit_rows[0].target


# -------------------------------------------------------- 3. plain events
def test_every_event_type_has_a_plain_sentence():
    assert set(events.PLAIN) == set(events.LABELS)
    for sentence in events.PLAIN.values():
        lowered = sentence.lower()
        assert "no payment was taken" in lowered or \
            "no extra payment was taken" in lowered, sentence


async def test_security_events_are_plain_words_with_summary(client):
    org = await make_org()
    await signin(client)
    _, location_id = await _org_rows(org["org_id"])
    kiosk_id = await _seed_kiosk(org["org_id"], location_id, "Till")
    await _seed_event(org["org_id"], kiosk_id, events.REPEATED)
    await _seed_event(org["org_id"], kiosk_id, events.REPEATED)
    await _seed_event(org["org_id"], kiosk_id, events.BAD_SIGNATURE)

    page = await client.get("/app/security-events")
    assert page.status_code == 200
    assert "What happened" in page.text
    assert events.PLAIN[events.REPEATED] in page.text
    assert events.PLAIN[events.BAD_SIGNATURE] in page.text
    assert "Next step" in page.text
    assert "Source ref" not in page.text

    overview = await client.get("/app")
    assert "Gateway answers today" not in overview.text
    assert "Recent security events" not in overview.text


# ------------------------------------------------------------ 4. onboarding
async def test_onboarding_until_first_kiosk_and_first_payment(client):
    org = await make_org()
    await signin(client)
    location_id = await first_location(client)

    page = await client.get("/app")
    assert "Getting started" in page.text
    assert f'href="/app/locations/{location_id}/kiosks/new"' in page.text
    assert "Add your first kiosk" in page.text
    assert "Take your first payment once a kiosk is added" in page.text

    kiosk_id, _secret = await enrol_kiosk(client, location_id)
    page = await client.get("/app")
    assert "Getting started" in page.text
    assert "Done</span> Add your first kiosk" in page.text
    assert "To do</span> Take your first payment" in page.text
    assert 'href="/app/kiosks"' in page.text

    key_id, _ = await _org_rows(org["org_id"])
    await _seed_transaction(org["org_id"], key_id, kiosk_id)
    page = await client.get("/app")
    assert "Getting started" not in page.text


# ------------------------------------------------- 5. enable a disabled kiosk
async def test_disabled_kiosk_can_be_enabled_again(client):
    await make_org()
    await signin(client)
    kiosk_id, secret = await enrol_kiosk(client, await first_location(client))

    token = csrf((await client.get(f"/app/kiosks/{kiosk_id}")).text)
    disabled = await client.post(
        f"/app/kiosks/{kiosk_id}/disable", data={"csrf": token},
        follow_redirects=False,
    )
    assert disabled.status_code == 303

    page = await client.get(f"/app/kiosks/{kiosk_id}")
    assert f'action="/app/kiosks/{kiosk_id}/enable"' in page.text
    assert "Resume kiosk" in page.text
    assert "Pause kiosk stops payment codes until you resume it" in page.text
    assert "by enrolling it" not in page.text

    token = csrf(page.text)
    enabled = await client.post(
        f"/app/kiosks/{kiosk_id}/enable", data={"csrf": token},
        follow_redirects=False,
    )
    assert enabled.status_code == 303

    async with SessionLocal() as session:
        kiosk = await session.get(Kiosk, kiosk_id)
        assert kiosk.status == "active"
        audit_rows = (
            await session.execute(
                select(AuditLog).where(AuditLog.action == "kiosk.enabled")
            )
        ).scalars().all()
    assert len(audit_rows) == 1 and audit_rows[0].target

    # The same secret works again: the kiosk can issue codes.
    issued = await issue_code(client, kiosk_id, secret)
    assert issued["request_id"]


async def test_revoked_kiosk_cannot_be_enabled(client):
    await make_org()
    await signin(client)
    kiosk_id, _secret = await enrol_kiosk(
        client, await first_location(client), name="Doomed"
    )
    token = csrf((await client.get(f"/app/kiosks/{kiosk_id}")).text)
    await client.post(f"/app/kiosks/{kiosk_id}/disable", data={"csrf": token})
    token = csrf((await client.get(f"/app/kiosks/{kiosk_id}")).text)
    await client.post(f"/app/kiosks/{kiosk_id}/revoke", data={"csrf": token})

    page = await client.get(f"/app/kiosks/{kiosk_id}")
    assert f'action="/app/kiosks/{kiosk_id}/enable"' not in page.text
    assert "disconnected permanently" in page.text and "cannot be undone" in page.text

    token = csrf((await client.get("/app")).text)
    await client.post(f"/app/kiosks/{kiosk_id}/enable", data={"csrf": token})

    async with SessionLocal() as session:
        kiosk = await session.get(Kiosk, kiosk_id)
        assert kiosk.status == "revoked"
        audit_rows = (
            await session.execute(
                select(AuditLog).where(AuditLog.action == "kiosk.enabled")
            )
        ).scalars().all()
    assert audit_rows == []


async def test_enabling_needs_owner_or_manager(client):
    org = await make_org()
    await signin(client)
    kiosk_id, _secret = await enrol_kiosk(client, await first_location(client))
    token = csrf((await client.get(f"/app/kiosks/{kiosk_id}")).text)
    await client.post(f"/app/kiosks/{kiosk_id}/disable", data={"csrf": token})

    async with SessionLocal() as session:
        user = User(
            id=new_id(), email="viewer2@example.test",
            password_hash=await passwords.hash_password_async(PASSWORD),
        )
        session.add(user)
        await session.flush()
        session.add(Membership(
            id=new_id(), organisation_id=org["org_id"], user_id=user.id,
            role="viewer",
        ))
        await session.commit()

    from conftest import signout
    await signout(client)
    await signin(client, "viewer2@example.test")
    token = csrf((await client.get("/app")).text)
    response = await client.post(
        f"/app/kiosks/{kiosk_id}/enable", data={"csrf": token},
        follow_redirects=False,
    )
    assert response.status_code == 403

    async with SessionLocal() as session:
        assert (await session.get(Kiosk, kiosk_id)).status == "disabled"
