"""Standalone staff check page and trusted staff-check devices.

Covers: /staff-check works with a normal session and with a trusted
device cookie; the same states and wording as /app/check; POST only;
enrollment needs a full password + TOTP session and owner/manager;
the device cookie is refused on every other route, expires, is revoked
at once, stops when the enrolling user loses access, respects the
location scope, stores only the token hash, and never puts the plate
in a URL or an audit row.
"""

import re
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import Response
from sqlalchemy import select, update

from conftest import BASE, PASSWORD, csrf, signin, signout

from app.db import SessionLocal
from app.ids import new_id
from app.main import app
from app.models import (
    AuditLog, Membership, TrustedDevice, User,
)
from app.security import limits, passwords, sessions as session_security
from app.security import totp as totp_security
from app.settings import get_settings
from test_staff_check import add_location, add_payment, freeze_staff_clock, setup_org

DEVICE_COOKIE = "sc_device"


async def _add_member(org_id, email, role, location_ids, totp=True):
    """A member; enrolled in TOTP when totp is true (signin completes setup)."""
    from app.models import MembershipLocation, RecoveryCode

    async with SessionLocal() as session:
        user = User(
            id=new_id(), email=email,
            password_hash=passwords.hash_password(PASSWORD),
        )
        session.add(user)
        await session.flush()
        if totp:
            from conftest import TEST_TOTP_SECRET, _remember_totp
            user.totp_secret_enc = totp_security.encrypt_secret(
                TEST_TOTP_SECRET, get_settings().kek,
                user_id=user.id, purpose="active",
            )
            user.totp_enabled_at = datetime.now(timezone.utc)
            codes = totp_security.new_recovery_codes(8)
            for code in codes:
                session.add(RecoveryCode(
                    id=new_id(), user_id=user.id,
                    code_hash=totp_security.recovery_hash(code),
                ))
            _remember_totp(email, TEST_TOTP_SECRET, list(codes))
        membership = Membership(
            id=new_id(), organisation_id=org_id, user_id=user.id, role=role
        )
        session.add(membership)
        await session.flush()
        for location_id in location_ids:
            session.add(MembershipLocation(
                membership_id=membership.id, location_id=location_id
            ))
        await session.commit()
        return user.id, membership.id


def _set_cookie_value(response, name=DEVICE_COOKIE):
    for header in response.headers.get_list("set-cookie"):
        if header.startswith(f"{name}="):
            return header, header.split(";", 1)[0].split("=", 1)[1]
    return None, None


async def _enroll(client, label="Counter tablet"):
    """Sign in with password + TOTP and trust this device. Returns (raw, response)."""
    await signin(client)
    page = await client.get("/staff-check")
    assert page.status_code == 200, page.text
    response = await client.post(
        "/staff-check/device",
        data={"csrf": csrf(page.text), "label": label},
    )
    assert response.status_code == 200, response.text
    header, raw = _set_cookie_value(response)
    assert raw, response.headers
    return raw, response, header


def _device_client(raw):
    """A client that carries only the device cookie (no session)."""
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=BASE,
        cookies={DEVICE_COOKIE: raw},
    )


async def _device_post(client, value, context_type="parking_plate", location_id=""):
    page = await client.get("/staff-check")
    assert page.status_code == 200, page.text
    return await client.post(
        "/staff-check",
        data={
            "csrf": csrf(page.text), "context_type": context_type,
            "value": value, "location_id": location_id,
        },
    )


# --------------------------------------------------- standalone page (session)
async def test_standalone_page_same_states_and_wording(client, monkeypatch):
    setup = await setup_org()
    now = freeze_staff_clock(monkeypatch)
    await add_payment(setup, paid_at=now - timedelta(minutes=30),
                      duration=60, grace=10, value="ABC123")
    await add_payment(setup, paid_at=now - timedelta(minutes=65),
                      duration=60, grace=10, value="GRA111")
    await add_payment(setup, paid_at=now - timedelta(hours=3),
                      duration=60, grace=10, value="EXP111")
    await add_payment(setup, paid_at=now - timedelta(hours=1),
                      duration=None, value="UNK111", amount=300,
                      description="Printing")
    await add_payment(setup, paid_at=now - timedelta(hours=2),
                      duration=None, value="DUP111", amount=300,
                      description="Printing")
    await add_payment(setup, paid_at=now - timedelta(hours=1),
                      duration=None, value="DUP111", amount=300,
                      description="Printing")
    await signin(client)
    page = await client.get("/staff-check")
    assert page.status_code == 200, page.text
    # Own minimal layout, outside the dashboard: no sidebar, no dashboard nav.
    assert 'method="post" action="/staff-check"' in page.text
    assert "side-nav" not in page.text
    assert "data-staff-check-form" in page.text
    assert "/static/staff_check.js" in page.text

    paid = await _device_post(client, "abc 123")
    assert 'data-state="PAID"' in paid.text
    assert "Valid until" in paid.text
    assert 'data-auto-clear="60"' in paid.text
    assert "Checked at" in paid.text and "Europe/Vilnius" in paid.text
    assert "not proof of payment or non-payment" in paid.text
    assert "alone for a fine" in paid.text
    assert "This result clears in" in paid.text
    assert "Check another" in paid.text
    assert "data-staff-check-again" in paid.text
    grace = await _device_post(client, "GRA111")
    assert 'data-state="GRACE"' in grace.text and "Grace time" in grace.text
    expired = await _device_post(client, "EXP111")
    assert 'data-state="EXPIRED"' in expired.text
    assert "Paid time ended" in expired.text
    unknown = await _device_post(client, "UNK111")
    assert 'data-state="UNKNOWN"' in unknown.text
    assert "end time unknown" in unknown.text
    duplicate = await _device_post(client, "DUP111")
    assert 'data-state="UNKNOWN"' in duplicate.text
    assert "Possible duplicate: 2 approved payments today" in duplicate.text
    none = await _device_post(client, "NOPE99")
    assert 'data-state="NO_PAYMENT"' in none.text
    assert "No approved payment found" in none.text
    # Order number results use the same wording.
    await add_payment(setup, paid_at=now - timedelta(minutes=5),
                      duration=None, value="0042", amount=300,
                      description="Coffee", context_type="order_number")
    order = await _device_post(client, "0042", context_type="order_number")
    assert 'data-state="UNKNOWN"' in order.text
    assert "Paid today" in order.text
    # The dashboard check page still works.
    check = await client.get("/app/check")
    assert check.status_code == 200
    assert "Staff check" in check.text


async def test_standalone_post_only_and_plate_never_in_url(client, db, caplog):
    setup = await setup_org()
    now = datetime.now(timezone.utc)
    await add_payment(setup, paid_at=now - timedelta(minutes=10),
                      duration=60, grace=10, value="ABC123")
    await signin(client)
    # GET never searches: a value in the query string is ignored and not echoed.
    get_try = await client.get("/staff-check?value=ABC123&context_type=parking_plate")
    assert get_try.status_code == 200
    assert "data-staff-check-result" not in get_try.text
    assert "ABC123" not in get_try.text
    assert get_try.request.method == "GET"
    # There is no GET search route.
    assert (await client.get("/staff-check/search")).status_code == 404
    with caplog.at_level("DEBUG"):
        result = await _device_post(client, "ABC 123")
    assert result.status_code == 200
    assert result.request.method == "POST"
    assert "ABC" not in str(result.url) and "123" not in str(result.url)
    assert 'data-state="PAID"' in result.text
    rows = (
        await db.execute(select(AuditLog).where(AuditLog.action == "check.searched"))
    ).scalars().all()
    assert rows and "state=PAID" in rows[0].target
    assert "ABC" not in rows[0].target and "123" not in rows[0].target
    assert "ABC" not in caplog.text


async def test_standalone_demo_allowed(client):
    setup = await setup_org(email="demo-owner@example.test", org_name="Demo Co")
    from app.models import Organisation
    async with SessionLocal() as session:
        await session.execute(
            update(Organisation).where(Organisation.id == setup["org_id"])
            .values(is_demo=True)
        )
        await session.execute(
            update(User).where(User.id == setup["user_id"]).values(
                is_demo=True, totp_demo_exempt=True,
                totp_enabled_at=None, totp_secret_enc=None,
            )
        )
        await session.commit()
    now = datetime.now(timezone.utc)
    await add_payment(setup, paid_at=now - timedelta(minutes=10),
                      duration=60, grace=10, value="ABC123")
    await signin(client, "demo-owner@example.test")
    result = await _device_post(client, "ABC123")
    assert result.status_code == 200, result.text
    assert 'data-state="PAID"' in result.text


# --------------------------------------------------------------- enrollment
async def test_enrollment_needs_full_totp_session(client):
    setup = await setup_org()
    # A session cookie earned with the password only (no TOTP claim) is refused.
    async with SessionLocal() as db:
        user = await db.get(User, setup["user_id"])
        version = user.session_version
    forged = Response()
    session_security.issue(
        forged, user_id=setup["user_id"], organisation_id=setup["org_id"],
        csrf="csrf-token", secret=get_settings().session_secret, secure=False,
        version=version, amr="password",
    )
    raw_session = forged.headers["set-cookie"].split(";", 1)[0].split("=", 1)[1]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=BASE,
        cookies={session_security.COOKIE: raw_session},
    ) as password_only:
        page = await password_only.get("/staff-check")
        assert page.status_code == 200, page.text
        assert "Use this device for staff check" not in page.text
        refused = await password_only.post(
            "/staff-check/device",
            data={"csrf": "csrf-token", "label": "Counter tablet"},
        )
        assert refused.status_code == 403
        assert DEVICE_COOKIE not in refused.cookies
    # A normal password + TOTP session may enroll.
    raw, response, header = await _enroll(client, label="Front desk tablet")
    assert "HttpOnly" in header
    assert "samesite=lax" in header.lower()
    assert "Path=/staff-check" in header
    assert "Counter" not in header and raw not in response.text
    # The confirmation names the device, who enrolled it and the dates.
    assert "This device is now trusted for staff check" in response.text
    assert "Front desk tablet" in response.text
    assert "owner@example.test" in response.text
    # Only the SHA-256 hash is stored.
    async with SessionLocal() as db:
        device = (await db.execute(select(TrustedDevice))).scalar_one()
        assert device.token_hash != raw.encode()
        assert len(device.token_hash) == 32
        import hashlib
        assert device.token_hash == hashlib.sha256(raw.encode()).digest()
        assert device.label == "Front desk tablet"
        assert device.created_by == setup["user_id"]
        assert device.expires_at - device.created_at == timedelta(days=30)
    # Enrollment is rotated: a second enrollment gives a new token and
    # revokes the old row.
    page = await client.get("/staff-check")
    second = await client.post(
        "/staff-check/device",
        data={"csrf": csrf(page.text), "label": "Front desk tablet"},
    )
    assert second.status_code == 200
    _, raw2 = _set_cookie_value(second)
    assert raw2 and raw2 != raw
    async with SessionLocal() as db:
        rows = (await db.execute(select(TrustedDevice))).scalars().all()
        active = [row for row in rows if row.revoked_at is None]
        assert len(active) == 1
        assert active[0].token_hash != device.token_hash


async def test_enrollment_owner_or_manager_only(client):
    setup = await setup_org()
    await _add_member(setup["org_id"], "viewer@example.test", "viewer",
                      [setup["location_id"]])
    await signin(client, "viewer@example.test")
    page = await client.get("/staff-check")
    assert page.status_code == 200
    assert "Use this device for staff check" not in page.text
    refused = await client.post(
        "/staff-check/device",
        data={"csrf": csrf(page.text), "label": "Counter tablet"},
    )
    assert refused.status_code == 403
    async with SessionLocal() as db:
        assert (await db.execute(select(TrustedDevice))).scalars().all() == []


# ------------------------------------------------------------ device use
async def test_device_works_on_standalone_staff_check_only(client):
    setup = await setup_org()
    now = datetime.now(timezone.utc)
    await add_payment(setup, paid_at=now - timedelta(minutes=10),
                      duration=60, grace=10, value="ABC123")
    raw, _, _ = await _enroll(client, label="Counter tablet")
    async with _device_client(raw) as device:
        page = await device.get("/staff-check")
        assert page.status_code == 200, page.text
        assert 'data-trusted-device' in page.text
        assert "Counter tablet" in page.text
        assert "owner@example.test" in page.text
        assert "Use this device for staff check" not in page.text
        result = await _device_post(device, "ABC 123")
        assert result.status_code == 200, result.text
        assert 'data-state="PAID"' in result.text
        assert "Valid until" in result.text
    # Refused on every other route: dashboard, settings, CSV, ops, mutations.
    other = [
        ("GET", "/app"),
        ("GET", "/app/check"),
        ("GET", "/app/settings"),
        ("GET", "/app/users"),
        ("GET", "/app/transactions"),
        ("GET", "/ops"),
        ("GET", "/app/transactions/export"),
        ("POST", "/app/staff-devices/whatever/revoke"),
        ("POST", "/app/settings/name"),
        ("POST", "/app/users/invite"),
        ("POST", "/app/check"),
        ("POST", "/signout"),
    ]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=BASE,
    ) as raw_client:
        for method, path in other:
            response = await raw_client.request(
                method, path, headers={"Cookie": f"{DEVICE_COOKIE}={raw}"},
            )
            assert response.status_code == 403, (method, path, response.status_code)
    # Enrollment needs the full session, not the device cookie.
    async with _device_client(raw) as device:
        enroll_try = await device.post(
            "/staff-check/device", data={"csrf": "x", "label": "Another"}
        )
        assert enroll_try.status_code in (401, 403)
    # A bad CSRF token on the device form is refused.
    async with _device_client(raw) as device:
        bad = await device.post(
            "/staff-check",
            data={"csrf": "wrong", "context_type": "parking_plate", "value": "ABC123"},
        )
        assert bad.status_code == 400
    # Audit: device use and enrollment rows exist, no raw token in any target.
    async with SessionLocal() as db:
        rows = (await db.execute(select(AuditLog))).scalars().all()
        actions = {row.action for row in rows}
        assert "check.device_enrolled" in actions
        assert "check.device_used" in actions
        assert "check.searched" in actions
        for row in rows:
            assert raw not in (row.target or "")
        import hashlib
        assert hashlib.sha256(raw.encode()).digest() not in (b"",)


async def test_signout_of_session_keeps_device_but_revoke_stops_it(client):
    setup = await setup_org()
    now = datetime.now(timezone.utc)
    await add_payment(setup, paid_at=now - timedelta(minutes=10),
                      duration=60, grace=10, value="ABC123")
    raw, _, _ = await _enroll(client, label="Counter tablet")
    async with SessionLocal() as db:
        device_id = (await db.execute(select(TrustedDevice))).scalar_one().id
    # The device is listed in the dashboard for the owner/manager.
    page = await client.get("/app/check")
    assert "Staff-check devices" in page.text
    assert "Counter tablet" in page.text and "owner@example.test" in page.text
    # Signing out of the enrolling session does not revoke the device.
    await signout(client)
    async with _device_client(raw) as device:
        still = await device.get("/staff-check")
        assert still.status_code == 200, still.text
    # Revoke from the dashboard (owner/manager, CSRF).
    await signin(client)
    page = await client.get("/app/check")
    revoked = await client.post(
        f"/app/staff-devices/{device_id}/revoke", data={"csrf": csrf(page.text)},
        follow_redirects=False,
    )
    assert revoked.status_code == 303
    async with SessionLocal() as db:
        row = await db.get(TrustedDevice, device_id)
        await db.refresh(row)
        assert row.revoked_at is not None
        audit_rows = (
            await db.execute(
                select(AuditLog).where(AuditLog.action == "check.device_revoked")
            )
        ).scalars().all()
        assert audit_rows and "Counter tablet" in audit_rows[0].target
        for entry in audit_rows:
            assert raw not in (entry.target or "")
    # The revoked device is refused at once.
    async with _device_client(raw) as device:
        denied = await device.get("/staff-check")
        assert denied.status_code == 403
        denied_post = await device.post(
            "/staff-check", data={"csrf": "x", "value": "ABC123"},
        )
        assert denied_post.status_code == 403


async def test_viewer_cannot_list_or_revoke_devices(client):
    setup = await setup_org()
    await _add_member(setup["org_id"], "viewer@example.test", "viewer",
                      [setup["location_id"]])
    owner_page = await client.get("/staff-check")
    raw, _, _ = await _enroll(client, label="Counter tablet")
    async with SessionLocal() as db:
        device_id = (await db.execute(select(TrustedDevice))).scalar_one().id
    await signout(client)
    await signin(client, "viewer@example.test")
    page = await client.get("/app/check")
    assert page.status_code == 200
    assert "Staff-check devices" not in page.text
    refused = await client.post(
        f"/app/staff-devices/{device_id}/revoke", data={"csrf": csrf(page.text)},
    )
    assert refused.status_code == 403
    async with SessionLocal() as db:
        row = await db.get(TrustedDevice, device_id)
        await db.refresh(row)
        assert row.revoked_at is None


async def test_expired_device_refused(client):
    setup = await setup_org()
    raw, _, _ = await _enroll(client)
    async with SessionLocal() as db:
        await db.execute(
            update(TrustedDevice).values(
                expires_at=datetime.now(timezone.utc) - timedelta(seconds=1)
            )
        )
        await db.commit()
    async with _device_client(raw) as device:
        response = await device.get("/staff-check")
        assert response.status_code == 403
        assert "data-staff-check-result" not in response.text
        post = await device.post(
            "/staff-check", data={"csrf": "x", "value": "ABC123"},
        )
        assert post.status_code == 403


async def test_removed_user_and_lost_role_refuse_device(client):
    setup = await setup_org()
    manager_id, membership_id = await _add_member(
        setup["org_id"], "manager@example.test", "manager", [setup["location_id"]]
    )
    await signin(client, "manager@example.test")
    page = await client.get("/staff-check")
    response = await client.post(
        "/staff-check/device",
        data={"csrf": csrf(page.text), "label": "Counter tablet"},
    )
    assert response.status_code == 200
    _, raw = _set_cookie_value(response)
    async with _device_client(raw) as device:
        assert (await device.get("/staff-check")).status_code == 200
    # Removing the membership stops the device.
    async with SessionLocal() as db:
        await db.execute(
            update(Membership).where(Membership.id == membership_id)
            .values(deactivated_at=datetime.now(timezone.utc))
        )
        await db.commit()
    async with _device_client(raw) as device:
        assert (await device.get("/staff-check")).status_code == 403
    # Reactivating but demoting the user below owner/manager stops it too.
    async with SessionLocal() as db:
        await db.execute(
            update(Membership).where(Membership.id == membership_id)
            .values(deactivated_at=None, role="viewer")
        )
        await db.commit()
    async with _device_client(raw) as device:
        assert (await device.get("/staff-check")).status_code == 403


async def test_device_location_scope_enforced(client):
    setup = await setup_org()
    other_location, other_kiosk = await add_location(
        setup["org_id"], "Parking, Vilnius"
    )
    now = datetime.now(timezone.utc)
    await add_payment(setup, paid_at=now - timedelta(minutes=10),
                      duration=60, grace=10, value="ABC123",
                      kiosk_id=other_kiosk)
    await _add_member(setup["org_id"], "manager@example.test", "manager",
                      [setup["location_id"]])
    await signin(client, "manager@example.test")
    page = await client.get("/staff-check")
    response = await client.post(
        "/staff-check/device",
        data={"csrf": csrf(page.text), "label": "Counter tablet"},
    )
    assert response.status_code == 200
    _, raw = _set_cookie_value(response)
    async with _device_client(raw) as device:
        # The plate paid at the other location is out of scope.
        result = await _device_post(device, "ABC123")
        assert result.status_code == 200
        assert 'data-state="NO_PAYMENT"' in result.text
        # Naming that location is refused, not widened.
        refused = await _device_post(device, "ABC123", location_id=other_location)
        assert refused.status_code == 404
        get_refused = await device.get(f"/staff-check?location_id={other_location}")
        assert get_refused.status_code == 404
        # The location select shows only the scoped location.
        form = await device.get("/staff-check")
        assert "Parking, Vilnius" not in form.text


async def test_device_rate_limited(client):
    setup = await setup_org()
    raw, _, _ = await _enroll(client)
    key = f"{setup['org_id']}:{setup['user_id']}:device"
    while limits.allow("staff_device_use", key):
        pass
    async with _device_client(raw) as device:
        refused = await device.get("/staff-check")
        assert refused.status_code == 429


# ------------------------------------------- type-aware standalone wording
async def test_standalone_parking_wording_matches_context(client):
    setup = await setup_org(context_type="parking_plate")
    now = datetime.now(timezone.utc)
    await add_payment(setup, paid_at=now - timedelta(minutes=10),
                      duration=60, grace=10, value="ABC123")
    await signin(client)
    page = await client.get("/staff-check")
    assert page.status_code == 200, page.text
    assert "Vehicle plate (exact)" in page.text
    assert 'placeholder="e.g. ABC 123"' in page.text
    assert "Type the exact vehicle plate" in page.text
    assert "Order number (exact)" not in page.text
    assert 'value="order_number"' not in page.text
    result = await _device_post(client, "ABC 123")
    assert 'data-state="PAID"' in result.text
    assert "Vehicle plate: <strong>ABC 123</strong>" in result.text


async def test_standalone_cafe_order_wording_matches_context(client):
    setup = await setup_org(org_name="Cafe, UAB", context_type="order_number")
    now = datetime.now(timezone.utc)
    await add_payment(setup, paid_at=now - timedelta(minutes=5),
                      duration=None, value="0042", amount=300,
                      description="Coffee", context_type="order_number")
    await signin(client)
    page = await client.get("/staff-check")
    assert page.status_code == 200, page.text
    assert "Order number (exact)" in page.text
    assert 'placeholder="e.g. 0042"' in page.text
    assert "1 to 6 digits" in page.text
    assert "Vehicle plate (exact)" not in page.text
    assert 'value="parking_plate"' not in page.text
    result = await _device_post(client, "0042", context_type="order_number")
    assert 'data-state="UNKNOWN"' in result.text
    assert "Order number: <strong>0042</strong>" in result.text


async def test_standalone_table_wording_matches_context(client):
    setup = await setup_org(org_name="Bistro, UAB", context_type="table")
    now = datetime.now(timezone.utc)
    await add_payment(setup, paid_at=now - timedelta(minutes=5),
                      duration=None, value="007", amount=300,
                      description="Lunch", context_type="table")
    await signin(client)
    page = await client.get("/staff-check")
    assert page.status_code == 200, page.text
    assert "Table number (exact)" in page.text
    assert 'placeholder="e.g. 7"' in page.text
    assert "1 to 3 digits" in page.text
    assert "Order number (exact)" not in page.text
    result = await _device_post(client, "007", context_type="table")
    assert 'data-state="UNKNOWN"' in result.text
    assert "Table number: <strong>007</strong>" in result.text


async def test_standalone_print_job_wording_matches_kiosk_label(client):
    setup = await setup_org(
        org_name="Library, UAB", context_type="custom",
        context_label="Print job code",
    )
    now = datetime.now(timezone.utc)
    await add_payment(
        setup, paid_at=now - timedelta(minutes=5), value="P-042",
        amount=300, description="Printing", context_type="custom",
        context_label="Print job code",
    )
    await signin(client)
    page = await client.get("/staff-check")
    assert page.status_code == 200, page.text
    # The field uses the same custom label as the kiosk, with a print
    # job example and help, not the old order-number wording.
    assert "Print job code (exact)" in page.text
    assert 'placeholder="e.g. P-042"' in page.text
    assert "print job name or code" in page.text
    assert "Order number (exact)" not in page.text
    assert 'value="order_number"' not in page.text
    result = await _device_post(client, "P-042", context_type="custom")
    assert result.status_code == 200, result.text
    assert 'data-state="UNKNOWN"' in result.text
    assert "Print job code: <strong>P-042</strong>" in result.text
    # Server validation uses the kiosk label and the same format.
    bad = await _device_post(client, "P 042", context_type="custom")
    assert bad.status_code == 400
    assert "print job code is up to 20 letters" in bad.text
    assert "P-042" in bad.text
