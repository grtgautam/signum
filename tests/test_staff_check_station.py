"""Standalone staff check page.

Covers: /staff-check works with a normal signed-in session (password plus
TOTP for real accounts), the same states and wording as /app/check, POST
only, demo allowed, and the plate never lands in a URL or an audit row.
It also checks the removed shared-tablet device path: no enrollment route,
no device cookie access, and no device audit rows.
"""

from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update

from conftest import PASSWORD, csrf, signin

from app.db import SessionLocal
from app.ids import new_id
from app.models import AuditLog, Membership, User
from app.security import passwords
from app.security import totp as totp_security
from app.settings import get_settings
from test_staff_check import add_payment, freeze_staff_clock, setup_org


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


async def _staff_post(client, value, context_type="parking_plate", location_id=""):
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

    paid = await _staff_post(client, "abc 123")
    assert 'data-state="PAID"' in paid.text
    assert "Valid until" in paid.text
    assert 'data-auto-clear="60"' in paid.text
    assert "Checked at" in paid.text and "Europe/Vilnius" in paid.text
    assert "not proof of payment or non-payment" in paid.text
    assert "alone for a fine" in paid.text
    assert "This result clears in" in paid.text
    assert "Check another" in paid.text
    assert "data-staff-check-again" in paid.text
    grace = await _staff_post(client, "GRA111")
    assert 'data-state="GRACE"' in grace.text and "Grace time" in grace.text
    expired = await _staff_post(client, "EXP111")
    assert 'data-state="EXPIRED"' in expired.text
    assert "Paid time ended" in expired.text
    unknown = await _staff_post(client, "UNK111")
    assert 'data-state="UNKNOWN"' in unknown.text
    assert "end time unknown" in unknown.text
    duplicate = await _staff_post(client, "DUP111")
    assert 'data-state="UNKNOWN"' in duplicate.text
    assert "Possible duplicate: 2 approved payments today" in duplicate.text
    none = await _staff_post(client, "NOPE99")
    assert 'data-state="NO_PAYMENT"' in none.text
    assert "No approved payment found" in none.text
    # Order number results use the same wording.
    await add_payment(setup, paid_at=now - timedelta(minutes=5),
                      duration=None, value="0042", amount=300,
                      description="Coffee", context_type="order_number")
    order = await _staff_post(client, "0042", context_type="order_number")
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
        result = await _staff_post(client, "ABC 123")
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
    # Signed-in staff checks have no per-account rate limit.
    token = csrf((await client.get("/staff-check")).text)
    for _ in range(61):
        repeated = await client.post(
            "/staff-check",
            data={
                "csrf": token, "context_type": "parking_plate",
                "value": "ABC123", "location_id": "",
            },
        )
        assert repeated.status_code == 200, repeated.text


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
    result = await _staff_post(client, "ABC123")
    assert result.status_code == 200, result.text
    assert 'data-state="PAID"' in result.text


# --------------------------------------------------- session only, no devices
async def test_standalone_requires_session_and_has_no_device_path(client, db):
    setup = await setup_org()
    now = datetime.now(timezone.utc)
    await add_payment(setup, paid_at=now - timedelta(minutes=10),
                      duration=60, grace=10, value="ABC123")
    # No session: the page redirects to sign-in.
    anon = await client.get("/staff-check", follow_redirects=False)
    assert anon.status_code == 303
    assert anon.headers["location"].startswith("/signin")
    # An old trusted-device cookie grants no access and is ignored.
    client.cookies.set("sc_device", "not-a-token")
    denied = await client.get("/staff-check", follow_redirects=False)
    assert denied.status_code == 303
    assert denied.headers["location"].startswith("/signin")
    await signin(client)
    page = await client.get("/staff-check")
    assert page.status_code == 200, page.text
    assert "data-trusted-device" not in page.text
    assert "Use this device for staff check" not in page.text
    assert "/staff-check/device" not in page.text
    assert all("sc_device" not in header for header in page.headers.get_list("set-cookie"))
    token = csrf(page.text)
    gone = await client.post(
        "/staff-check/device",
        data={"csrf": token, "label": "Front desk tablet"},
        follow_redirects=False,
    )
    assert gone.status_code == 404
    result = await _staff_post(client, "ABC 123")
    assert result.status_code == 200, result.text
    assert 'data-state="PAID"' in result.text
    rows = (await db.execute(select(AuditLog))).scalars().all()
    actions = {row.action for row in rows}
    assert "check.searched" in actions
    assert not any(action.startswith("check.device_") for action in actions)


# ------------------------------------------- type-aware standalone wording
async def test_standalone_parking_wording_matches_context(client):
    setup = await setup_org(context_type="parking_plate")
    now = datetime.now(timezone.utc)
    await add_payment(setup, paid_at=now - timedelta(minutes=10),
                      duration=60, grace=10, value="ABC123")
    await signin(client)
    page = await client.get("/staff-check")
    assert page.status_code == 200, page.text
    assert "Vehicle plate" in page.text
    assert 'placeholder="e.g. ABC 123"' in page.text
    assert "Type the vehicle plate" in page.text
    assert "Order number" not in page.text
    assert 'value="order_number"' not in page.text
    result = await _staff_post(client, "ABC 123")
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
    assert "Order number" in page.text
    assert 'placeholder="e.g. 0042"' in page.text
    assert "1 to 6 digits" in page.text
    assert "Vehicle plate" not in page.text
    assert 'value="parking_plate"' not in page.text
    result = await _staff_post(client, "0042", context_type="order_number")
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
    assert "Table number" in page.text
    assert 'placeholder="e.g. 7"' in page.text
    assert "1 to 3 digits" in page.text
    assert "Order number" not in page.text
    result = await _staff_post(client, "007", context_type="table")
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
    assert "Print job code" in page.text
    assert 'placeholder="e.g. P-042"' in page.text
    assert "print job name or code" in page.text
    assert "Order number" not in page.text
    assert 'value="order_number"' not in page.text
    result = await _staff_post(client, "P-042", context_type="custom")
    assert result.status_code == 200, result.text
    assert 'data-state="UNKNOWN"' in result.text
    assert "Print job code: <strong>P-042</strong>" in result.text
    # Server validation uses the kiosk label and the same format.
    bad = await _staff_post(client, "P 042", context_type="custom")
    assert bad.status_code == 400
    assert "print job code is up to 20 letters" in bad.text
    assert "P-042" in bad.text
