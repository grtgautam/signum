"""Staff check: timed presets, snapshot, chain states, scope, audit.

Covers the small locked version: optional preset duration, issue
snapshot, valid_until on approved pay only, stacking extensions,
grace, unknown/no-payment, location + organisation scope, audit
without the checked value, and the demo allowlist.
"""

import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import select, update

from conftest import PASSWORD, csrf, make_org, signin, signout

from app.db import SessionLocal
from app.ids import new_id
from app.models import (
    AuditLog, Kiosk, Location, Membership, MembershipLocation,
    Organisation, PaymentRequest, Transaction, User,
)
from app.security import passwords
from app.services import kiosks, payments, staff_check
from app.services.kiosks import KioskAuth
from app.settings import get_settings

ROOT = Path(__file__).resolve().parents[1]
PARKING_PRESETS = [
    {"label": "Parking 30 minutes", "amount_minor": 250, "duration_minutes": 30},
    {"label": "Parking 1 hour", "amount_minor": 500, "duration_minutes": 60},
    {"label": "Parking 2 hours", "amount_minor": 700, "duration_minutes": 120},
]


CONTEXT_LABELS = {
    "parking_plate": "Vehicle plate",
    "order_number": "Order number",
    "table": "Table number",
    "custom": "Custom label",
}


async def setup_org(*, email="owner@example.test", org_name="Evertas, UAB",
                    presets=None, context_type="parking_plate",
                    context_label=None):
    info = await make_org(email=email, org_name=org_name)
    async with SessionLocal() as session:
        org = await session.get(Organisation, info["org_id"])
        location = (
            await session.execute(
                select(Location).where(Location.organisation_id == info["org_id"])
            )
        ).scalars().first()
        kiosk = Kiosk(
            id=new_id(), location_id=location.id, organisation_id=info["org_id"],
            name="Parking kiosk 1", secret_hash=b"x" * 32, status="active",
            amount_presets=presets if presets is not None else [dict(p) for p in PARKING_PRESETS],
            max_amount_minor=2000,
            context_type=context_type,
            context_label=context_label or CONTEXT_LABELS.get(context_type, "Custom label"),
        )
        session.add(kiosk)
        await session.commit()
        return {
            **info, "location_id": location.id, "kiosk_id": kiosk.id,
            "key_id": org.signing_key_id,
        }


async def add_location(org_id, name):
    async with SessionLocal() as session:
        location = Location(id=new_id(), organisation_id=org_id, name=name)
        session.add(location)
        await session.flush()
        kiosk = Kiosk(
            id=new_id(), location_id=location.id, organisation_id=org_id,
            name=f"{name} kiosk", secret_hash=b"x" * 32, status="active",
            amount_presets=[dict(p) for p in PARKING_PRESETS],
            context_type="parking_plate", context_label="Vehicle plate",
        )
        session.add(kiosk)
        await session.commit()
        return location.id, kiosk.id


async def add_payment(setup, *, paid_at, duration=None, grace=0, value="ABC123",
                      amount=500, description="Parking 1 hour",
                      context_type="parking_plate", kiosk_id=None,
                      status="approved", context_label=None):
    async with SessionLocal() as session:
        row = PaymentRequest(
            id=new_id(), organisation_id=setup["org_id"],
            kiosk_id=kiosk_id or setup["kiosk_id"], ref=new_id(),
            description=description, amount_minor=amount, currency="EUR",
            nonce=new_id() + new_id(), key_id=setup["key_id"],
            issued_at=paid_at - timedelta(seconds=40),
            expires_at=paid_at + timedelta(seconds=50),
            status="paid" if status == "approved" else "declined",
            context_type=context_type,
            context_label=context_label or CONTEXT_LABELS.get(
                context_type, "Custom label"
            ),
            context_value=value,
            duration_minutes=duration, grace_minutes_snapshot=grace,
            valid_until=(
                paid_at + timedelta(minutes=duration)
                if duration and status == "approved" else None
            ),
        )
        session.add(row)
        await session.flush()
        session.add(Transaction(
            id=new_id(), payment_request_id=row.id, reference=new_id(),
            status=status, amount_minor=amount, created_at=paid_at,
        ))
        await session.commit()
        return row.id


async def check_post(client, value="ABC 123", context_type="parking_plate",
                     location_id=""):
    page = await client.get("/app/check")
    assert page.status_code == 200, page.text
    return await client.post(
        "/app/check",
        data={
            "csrf": csrf(page.text), "context_type": context_type,
            "value": value, "location_id": location_id,
        },
    )


def payment(paid_at, duration=None, grace=0):
    return staff_check.CheckPayment(
        paid_at=paid_at, duration_minutes=duration, grace_minutes=grace,
    )


STAFF_CLOCK = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)


class _FixedStaffDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        return STAFF_CLOCK.astimezone(tz) if tz else STAFF_CLOCK.replace(tzinfo=None)


def freeze_staff_clock(monkeypatch):
    """Fix the staff-check clock at 14:00 Vilnius, away from midnight."""
    monkeypatch.setattr(staff_check, "datetime", _FixedStaffDateTime)
    return STAFF_CLOCK


# ---------------------------------------------------------- preset duration
def test_preset_duration_stored_only_when_set_and_validated():
    values = kiosks.parse_amount_settings(
        preset_labels=["Parking 1 hour", "Printing"],
        preset_amounts=["5.00", "3.00"],
        preset_durations=["60", ""],
    )
    assert values.presets == [
        {"label": "Parking 1 hour", "amount_minor": 500, "duration_minutes": 60},
        {"label": "Printing", "amount_minor": 300},
    ]
    assert "duration_minutes" not in values.presets[1]
    for bad in ("0", "43201", "-5", "1.5", "abc", "60 min"):
        with pytest.raises(kiosks.KioskError, match="covers the payment"):
            kiosks.parse_amount_settings(
                preset_labels=["Parking"], preset_amounts=["5.00"],
                preset_durations=[bad],
            )
    # Bounds are accepted.
    for good in ("1", "43200"):
        parsed = kiosks.parse_amount_settings(
            preset_labels=["Parking"], preset_amounts=["5.00"],
            preset_durations=[good],
        )
        assert parsed.presets[0]["duration_minutes"] == int(good)
    # Duplicate preset labels are always ambiguous on the kiosk buttons.
    with pytest.raises(kiosks.KioskError, match="different text"):
        kiosks.parse_amount_settings(
            preset_labels=["Parking", "Parking"],
            preset_amounts=["5.00", "5.00"],
            preset_durations=["60", "120"],
        )
    # Duration alone still needs label and amount.
    with pytest.raises(kiosks.KioskError, match="Enter text for price button"):
        kiosks.parse_amount_settings(
            preset_labels=[""], preset_amounts=[""], preset_durations=["60"],
        )


async def test_settings_form_saves_duration_and_refuses_bad(client, db):
    setup = await setup_org(presets=[])
    await signin(client)
    page = await client.get(f"/app/kiosks/{setup['kiosk_id']}")
    assert 'name="preset_duration_1"' in page.text
    saved = await client.post(
        f"/app/kiosks/{setup['kiosk_id']}/settings",
        data={
            "csrf": csrf(page.text), "amount_mode": "customer",
            "context_type": "parking_plate", "context_label": "",
            "background_scene": "", "max_amount": "20.00", "show_presets": "1",
            "preset_label_1": "Parking 1 hour", "preset_amount_1": "5.00",
            "preset_duration_1": "60",
            "preset_label_2": "Printing", "preset_amount_2": "3.00",
            "preset_duration_2": "",
        },
        follow_redirects=False,
    )
    assert saved.status_code == 303, saved.text
    stored = await db.get(Kiosk, setup["kiosk_id"])
    await db.refresh(stored)
    assert stored.amount_presets == [
        {"label": "Parking 1 hour", "amount_minor": 500, "duration_minutes": 60},
        {"label": "Printing", "amount_minor": 300},
    ]
    page = await client.get(f"/app/kiosks/{setup['kiosk_id']}")
    assert 'name="preset_duration_1" value="60"' in page.text
    assert "covers 60 min" in page.text
    refused = await client.post(
        f"/app/kiosks/{setup['kiosk_id']}/settings",
        data={
            "csrf": csrf(page.text), "amount_mode": "customer",
            "context_type": "parking_plate", "context_label": "",
            "background_scene": "", "max_amount": "20.00", "show_presets": "1",
            "preset_label_1": "Parking 1 hour", "preset_amount_1": "5.00",
            "preset_duration_1": "99999",
        },
    )
    assert refused.status_code == 400
    assert "duration" in refused.text
    await db.refresh(stored)
    assert stored.amount_presets[0]["duration_minutes"] == 60


def test_seed_and_wizard_parking_durations():
    spec = importlib.util.spec_from_file_location("seed", ROOT / "scripts/seed.py")
    seed = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(seed)
    assert [p["duration_minutes"] for p in seed.PARKING_PRESETS] == [30, 60, 120]
    from app.services import orgs
    assert [p[2] for p in orgs.BUSINESS_TEMPLATES["parking"]["presets"]] == [
        "30", "60", "120",
    ]
    script = (ROOT / "app/static/register_wizard.js").read_text()
    assert '"Parking 1 hour", "5.00", "60"' in script
    assert "preset-duration" in script


async def test_register_wizard_saves_parking_durations(client, db):
    page = await client.get("/register")
    assert 'name="preset_duration"' in page.text
    response = await client.post(
        "/register",
        data={
            "csrf": csrf(page.text), "agree_terms": "1",
            "email": "wizard-check@example.test",
            "password": PASSWORD, "org_name": "Wizard Parking, UAB",
            "business_type": "parking", "location_name": "Parking, Kaunas",
            "create_kiosk": "1", "kiosk_name": "Parking kiosk 1",
            "context_type": "parking_plate", "context_label": "Vehicle plate",
            "max_amount": "20.00",
            "preset_label": ["Parking 30 minutes", "Parking 1 hour", "Parking 2 hours"],
            "preset_amount": ["2.50", "5.00", "7.00"],
            "preset_duration": ["30", "60", "120"],
        },
        follow_redirects=False,
    )
    assert response.status_code == 200, response.text
    kiosk = (await db.execute(select(Kiosk))).scalar_one()
    assert [p["duration_minutes"] for p in kiosk.amount_presets] == [30, 60, 120]


# ---------------------------------------------------------- issue + pay
async def _issue_and_scan(setup, *, amount, description, value="ABC 123"):
    async with SessionLocal() as session:
        kiosk = await session.get(Kiosk, setup["kiosk_id"])
        location = await session.get(Location, setup["location_id"])
        org = await session.get(Organisation, setup["org_id"])
        issued = await payments.issue(
            session, KioskAuth(kiosk=kiosk, location=location, organisation=org),
            amount_minor=amount, currency="EUR", description=description,
            settings=get_settings(), context_value=value,
        )
        token_part = issued.address.split("/pay/", 1)[1]
        payload_b64, signature_b64 = token_part.rsplit(".", 1)
        outcome = await payments.open_address(
            session, payload_b64=payload_b64, signature_b64=signature_b64,
            source_address="203.0.113.10", settings=get_settings(),
        )
        assert isinstance(outcome, payments.Accepted), outcome
        return issued.request.id


async def _row(request_id):
    async with SessionLocal() as session:
        return await session.get(PaymentRequest, request_id)


async def test_issue_snapshots_exact_preset_and_pay_sets_valid_until(client):
    setup = await setup_org()
    request_id = await _issue_and_scan(
        setup, amount=500, description="Parking 1 hour"
    )
    row = await _row(request_id)
    assert row.duration_minutes == 60
    assert row.grace_minutes_snapshot == 10
    assert row.valid_until is None
    async with SessionLocal() as session:
        fresh = await session.get(PaymentRequest, request_id)
        outcome = await payments.pay(session, fresh)
    assert outcome.kind == "paid"
    row = await _row(request_id)
    async with SessionLocal() as session:
        transaction = (
            await session.execute(
                select(Transaction).where(
                    Transaction.payment_request_id == request_id
                )
            )
        ).scalar_one()
    assert row.valid_until == transaction.created_at + timedelta(minutes=60)
    # Changing the preset later cannot rewrite the snapshot.
    async with SessionLocal() as session:
        await session.execute(
            update(Kiosk).where(Kiosk.id == setup["kiosk_id"]).values(
                amount_presets=[
                    {"label": "Parking 1 hour", "amount_minor": 500,
                     "duration_minutes": 5}
                ]
            )
        )
        await session.commit()
    assert (await _row(request_id)).duration_minutes == 60


async def test_issue_no_snapshot_for_typed_amount_or_wrong_label(client):
    setup = await setup_org()
    # Same amount, not the preset label: description becomes the
    # context summary and no duration is bought.
    typed = await _issue_and_scan(setup, amount=500, description="whatever")
    assert (await _row(typed)).duration_minutes is None
    assert (await _row(typed)).grace_minutes_snapshot == 0
    # Preset label at the wrong amount: no exact match either.
    wrong = await _issue_and_scan(
        setup, amount=250, description="Parking 1 hour", value="DEF 456"
    )
    assert (await _row(wrong)).duration_minutes is None


async def test_declined_pay_keeps_valid_until_null_and_reclaim_idempotent(client):
    setup = await setup_org()
    declined_id = await _issue_and_scan(
        setup, amount=700, description="decline: card test", value="XYZ 789"
    )
    # The decline wording is not a preset label, so it is untimed;
    # force a duration to prove declined still keeps valid_until NULL.
    async with SessionLocal() as session:
        await session.execute(
            update(PaymentRequest).where(PaymentRequest.id == declined_id)
            .values(duration_minutes=120, grace_minutes_snapshot=10)
        )
        await session.commit()
        fresh = await session.get(PaymentRequest, declined_id)
        outcome = await payments.pay(session, fresh)
    assert outcome.kind == "declined"
    assert (await _row(declined_id)).valid_until is None

    # Reclaim: transaction recorded, final state lost in a crash.
    request_id = await _issue_and_scan(
        setup, amount=500, description="Parking 1 hour", value="GHI 111"
    )
    paid_at = datetime.now(timezone.utc) - timedelta(minutes=5)
    async with SessionLocal() as session:
        await session.execute(
            update(PaymentRequest).where(PaymentRequest.id == request_id)
            .values(
                status="paying",
                pay_claimed_at=paid_at - timedelta(minutes=2),
                session_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
            )
        )
        session.add(Transaction(
            id=new_id(), payment_request_id=request_id, reference=new_id(),
            status="approved", amount_minor=500, created_at=paid_at,
        ))
        await session.commit()
        fresh = await session.get(PaymentRequest, request_id)
        outcome = await payments.pay(session, fresh)
    assert outcome.kind == "paid"
    row = await _row(request_id)
    assert row.status == "paid"
    assert row.valid_until == paid_at + timedelta(minutes=60)
    # Paying again is the same outcome and does not move valid_until.
    async with SessionLocal() as session:
        fresh = await session.get(PaymentRequest, request_id)
        again = await payments.pay(session, fresh)
    assert again.kind == "paid"
    assert (await _row(request_id)).valid_until == paid_at + timedelta(minutes=60)


# ---------------------------------------------------------- pure chain
def test_chain_states_stacking_grace_and_windows():
    now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    # Valid.
    result = staff_check.evaluate(
        [payment(now - timedelta(minutes=30), 60, 10)], now=now
    )
    assert result.state == staff_check.PAID
    assert result.coverage_end == now + timedelta(minutes=30)
    # Grace: ended 5 minutes ago, 10 minutes of grace.
    result = staff_check.evaluate(
        [payment(now - timedelta(minutes=65), 60, 10)], now=now
    )
    assert result.state == staff_check.GRACE
    assert result.grace_end == now + timedelta(minutes=5)
    # Expired after grace, inside the 7-day display window.
    result = staff_check.evaluate(
        [payment(now - timedelta(hours=3), 60, 10)], now=now
    )
    assert result.state == staff_check.EXPIRED
    # Expired more than 7 days ago reads as no payment.
    result = staff_check.evaluate(
        [payment(now - timedelta(days=8), 60, 10)], now=now
    )
    assert result.state == staff_check.NO_PAYMENT
    # Stacking extension bought early adds after the current end:
    # 60 min from 11:00, another 60 bought at 11:30 -> until 13:00.
    result = staff_check.evaluate(
        [
            payment(now - timedelta(minutes=60), 60, 10),
            payment(now - timedelta(minutes=30), 60, 10),
        ],
        now=now,
    )
    assert result.state == staff_check.PAID
    assert result.coverage_end == now + timedelta(minutes=60)
    assert result.timed_count == 2 and result.duplicate
    # Extension bought after expiry starts from its own paid time.
    result = staff_check.evaluate(
        [
            payment(now - timedelta(hours=5), 60, 10),
            payment(now - timedelta(minutes=10), 30, 10),
        ],
        now=now,
    )
    assert result.state == staff_check.PAID
    assert result.coverage_end == now + timedelta(minutes=20)
    assert result.timed_count == 1
    # Untimed today: unknown end; several today: duplicate overlay.
    result = staff_check.evaluate([payment(now - timedelta(hours=1))], now=now)
    assert result.state == staff_check.UNKNOWN
    result = staff_check.evaluate(
        [payment(now - timedelta(hours=2)), payment(now - timedelta(hours=1))],
        now=now,
    )
    assert result.state == staff_check.UNKNOWN
    assert result.duplicate_untimed and result.untimed_today_count == 2
    # Untimed yesterday (Vilnius) does not count.
    result = staff_check.evaluate(
        [payment(now - timedelta(days=1))], now=now
    )
    assert result.state == staff_check.NO_PAYMENT
    # Nothing at all, and a declined payment is never fed in as timed
    # coverage by the query; the pure chain of nothing is NO_PAYMENT.
    assert staff_check.evaluate([], now=now).state == staff_check.NO_PAYMENT
    # No grace for a timed non-parking payment (grace snapshot 0).
    result = staff_check.evaluate(
        [payment(now - timedelta(minutes=65), 60, 0)], now=now
    )
    assert result.state == staff_check.EXPIRED


# ---------------------------------------------------------- page states
async def test_check_page_paid_grace_expired_unknown_no_payment(client, monkeypatch):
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
    page = await client.get("/app/check")
    assert "Staff check" in page.text
    assert 'method="post" action="/app/check"' in page.text

    paid = await check_post(client, "abc 123")
    assert paid.status_code == 200, paid.text
    assert 'data-state="PAID"' in paid.text
    assert "Valid until" in paid.text
    assert "Checked at" in paid.text and "Europe/Vilnius" in paid.text
    assert "not proof of payment or non-payment" in paid.text
    assert "alone for a fine" in paid.text
    assert 'data-auto-clear="60"' in paid.text
    assert "/static/staff_check.js" in paid.text

    grace = await check_post(client, "GRA111")
    assert 'data-state="GRACE"' in grace.text and "Grace time" in grace.text
    expired = await check_post(client, "EXP111")
    assert 'data-state="EXPIRED"' in expired.text
    assert "Expired" in expired.text and "Overstay" in expired.text
    unknown = await check_post(client, "UNK111")
    assert 'data-state="UNKNOWN"' in unknown.text
    assert "no duration recorded" in unknown.text and "do not fine" in unknown.text
    duplicate = await check_post(client, "DUP111")
    assert 'data-state="UNKNOWN"' in duplicate.text
    assert "Possible duplicate: 2 approved payments today" in duplicate.text
    none = await check_post(client, "NOPE99")
    assert 'data-state="NO_PAYMENT"' in none.text
    assert "No approved payment found at this location" in none.text
    assert "does not prove no payment was made" in none.text
    # Partial values and declined payments never match as paid.
    partial = await check_post(client, "ABC12")
    assert 'data-state="NO_PAYMENT"' in partial.text


async def test_check_stacking_extension_on_page(client):
    setup = await setup_org()
    now = datetime.now(timezone.utc)
    await add_payment(setup, paid_at=now - timedelta(minutes=50),
                      duration=60, grace=10, value="ABC123")
    await add_payment(setup, paid_at=now - timedelta(minutes=20),
                      duration=60, grace=10, value="ABC123")
    await signin(client)
    result = await check_post(client, "ABC123")
    assert 'data-state="PAID"' in result.text
    assert "2 timed payments counted together" in result.text
    expected = staff_check.vilnius_time(now + timedelta(minutes=70))
    assert expected in result.text


async def test_check_audit_without_plate_and_without_rate_limit(client, db):
    setup = await setup_org()
    now = datetime.now(timezone.utc)
    await add_payment(setup, paid_at=now - timedelta(minutes=10),
                      duration=60, grace=10, value="ABC123")
    await signin(client)
    result = await check_post(client, "ABC 123")
    assert result.status_code == 200
    rows = (
        await db.execute(select(AuditLog).where(AuditLog.action == "check.searched"))
    ).scalars().all()
    assert len(rows) == 1
    assert "state=PAID" in rows[0].target
    assert "ABC" not in rows[0].target and "123" not in rows[0].target
    # CSRF is required.
    page = await client.get("/app/check")
    bad = await client.post(
        "/app/check",
        data={"csrf": "wrong", "context_type": "parking_plate", "value": "ABC123"},
    )
    assert bad.status_code == 400
    assert csrf(page.text)
    # Signed-in staff checks have no per-account rate limit.
    token = csrf(page.text)
    for _ in range(61):
        repeated = await client.post(
            "/app/check",
            data={"csrf": token, "context_type": "parking_plate", "value": "ABC123"},
        )
        assert repeated.status_code == 200, repeated.text


async def _add_member(org_id, email, role, location_ids):
    async with SessionLocal() as session:
        user = User(
            id=new_id(), email=email,
            password_hash=passwords.hash_password(PASSWORD),
        )
        session.add(user)
        await session.flush()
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
        return user.id


async def test_check_scope_cross_location_and_cross_org(client):
    setup = await setup_org()
    other_location, other_kiosk = await add_location(setup["org_id"], "Parking, Vilnius")
    now = datetime.now(timezone.utc)
    await add_payment(setup, paid_at=now - timedelta(minutes=10),
                      duration=60, grace=10, value="ABC123",
                      kiosk_id=other_kiosk)
    # A second organisation with the same plate paid.
    other = await setup_org(email="other@example.test", org_name="Other, UAB")
    await add_payment(other, paid_at=now - timedelta(minutes=10),
                      duration=60, grace=10, value="ZZZ999")

    await _add_member(setup["org_id"], "viewer@example.test", "viewer",
                      [setup["location_id"]])
    await signin(client, "viewer@example.test")
    # Viewer may check, but only inside the assigned location.
    result = await check_post(client, "ABC123")
    assert 'data-state="NO_PAYMENT"' in result.text
    # The other organisation's payment is invisible too.
    result = await check_post(client, "ZZZ999")
    assert 'data-state="NO_PAYMENT"' in result.text
    # Naming a location outside scope is refused, not widened.
    page = await client.get("/app/check")
    refused = await client.post(
        "/app/check",
        data={"csrf": csrf(page.text), "context_type": "parking_plate",
              "value": "ABC123", "location_id": other_location},
    )
    assert refused.status_code == 404
    assert (await client.get(
        f"/app/check?location_id={other['location_id']}"
    )).status_code == 404
    await signout(client)

    # Owner sees both locations, and can narrow to one.
    await signin(client)
    result = await check_post(client, "ABC123")
    assert 'data-state="PAID"' in result.text
    assert "All my locations" in result.text
    narrowed = await check_post(
        client, "ABC123", location_id=setup["location_id"]
    )
    assert 'data-state="NO_PAYMENT"' in narrowed.text
    chosen = await check_post(client, "ABC123", location_id=other_location)
    assert 'data-state="PAID"' in chosen.text
    # Manager role may check as well.
    await signout(client)
    await _add_member(setup["org_id"], "manager@example.test", "manager",
                      [other_location])
    await signin(client, "manager@example.test")
    result = await check_post(client, "ABC123")
    assert 'data-state="PAID"' in result.text


async def test_check_demo_allowlisted(client):
    setup = await setup_org(email="demo-owner@example.test", org_name="Demo Co")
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
    result = await check_post(client, "ABC123")
    assert result.status_code == 200, result.text
    assert 'data-state="PAID"' in result.text


async def test_check_page_print_job_context_uses_kiosk_label(client):
    """A print shop's custom kiosk label drives the dashboard check page."""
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
    page = await client.get("/app/check")
    assert page.status_code == 200, page.text
    # The configured print context is the default; its label, placeholder,
    # example and help match it instead of the old order-number wording.
    assert "Print job code" in page.text
    assert 'placeholder="e.g. P-042"' in page.text
    assert "print job name or code" in page.text
    assert "Order number (exact)" not in page.text
    assert "value=\"order_number\" selected" not in page.text
    result = await check_post(client, "P-042", context_type="custom")
    assert result.status_code == 200, result.text
    assert "Print job code: <strong>P-042</strong>" in result.text
    assert 'data-state="UNKNOWN"' in result.text
    bad = await check_post(client, "P 042", context_type="custom")
    assert bad.status_code == 400
    assert "print job code is up to 20 letters" in bad.text
    assert "P-042" in bad.text
