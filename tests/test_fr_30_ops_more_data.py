"""FR-30 more /ops data: estate health, plan fit, attention flags.

Aggregates plus estate metadata, simulated money labelled, no decline rate (the simulator
declines on a test word). Pricing is by locations and kiosks together.
"""

import itertools
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from conftest import make_org, signin

from app.db import SessionLocal
from app.ids import new_id
from app.models import (
    AuditLog, Invitation, Kiosk, Location, Organisation, PaymentRequest,
    SecurityEvent, Transaction, User,
)
from app.services import ops_metrics, plans

_counter = itertools.count(1)
NOW = datetime.now(timezone.utc)


async def _kiosk(org_id, *, status="active", last_seen_at=None, background=None):
    n = next(_counter)
    async with SessionLocal() as session:
        location = (
            await session.execute(
                select(Location).where(Location.organisation_id == org_id)
            )
        ).scalars().first()
        kiosk = Kiosk(
            id=new_id(), location_id=location.id, organisation_id=org_id,
            name=f"Kiosk {n}", secret_hash=b"x" * 32, status=status,
            last_seen_at=last_seen_at, background_image=background,
        )
        session.add(kiosk)
        await session.commit()
        org = await session.get(Organisation, org_id)
        return kiosk.id, org.signing_key_id


async def _code(org_id, kiosk_id, key_id, *, issued_at=None, status="paid"):
    n = next(_counter)
    issued_at = issued_at or NOW
    async with SessionLocal() as session:
        request = PaymentRequest(
            id=new_id(), organisation_id=org_id, kiosk_id=kiosk_id,
            ref=f"REF-{n:05d}", description="Parking", amount_minor=500,
            currency="EUR", nonce=f"nonce-{n:020d}", key_id=key_id,
            issued_at=issued_at, expires_at=issued_at + timedelta(seconds=90),
            status=status, scanned_at=issued_at if status == "paid" else None,
        )
        session.add(request)
        await session.flush()
        if status == "paid":
            session.add(Transaction(
                id=new_id(), payment_request_id=request.id,
                reference=f"TX-{n:05d}", status="approved",
                amount_minor=500, created_at=issued_at,
            ))
        await session.commit()


async def _collect(now=None, search=""):
    async with SessionLocal() as session:
        return await ops_metrics.collect(session, now=now or NOW, search=search)


def _row(report, org_id):
    return next(r for r in report.rows if r.organisation_id == org_id)


def test_pricing_by_locations_and_kiosks():
    # Free: 1 location + 1 kiosk included, always zero estimate.
    assert plans.estimated_monthly_minor("free", 1, 1) == 0
    # Pro base 9 includes 1+1; cafe 1 location 2 kiosks = 9 + 6 = 15.
    assert plans.estimated_monthly_minor("pro", 2, 1) == 1500
    # Parking 1 location 4 kiosks = 9 + 3*6 = 27.
    assert plans.estimated_monthly_minor("pro", 4, 1) == 2700
    # Chain 3 locations 3 kiosks Pro = 9 + 2*6 + 2*4 = 29.
    assert plans.estimated_monthly_minor("pro", 3, 3) == 2900
    # Business base 19; 2 locations 2 kiosks = 19 + 12 + 8 = 39.
    assert plans.estimated_monthly_minor("business", 2, 2) == 3900
    # Nothing operating estimates at zero.
    assert plans.estimated_monthly_minor("pro", 0, 1) == 0
    assert plans.estimated_monthly_minor("pro", 1, 0) == 0


async def test_estate_health_and_attention_data(client):
    a = await make_org(email="ops@example.test", org_name="Alpha, UAB")
    fresh, key = await _kiosk(a["org_id"], last_seen_at=NOW - timedelta(hours=1),
                              background=b"1234567890")
    await _kiosk(a["org_id"], last_seen_at=NOW - timedelta(days=9))  # stale
    await _kiosk(a["org_id"], status="disabled")
    await _kiosk(a["org_id"], status="revoked")
    await _code(a["org_id"], fresh, key)
    async with SessionLocal() as session:
        session.add(PaymentRequest(
            id=new_id(), organisation_id=a["org_id"], kiosk_id=fresh,
            ref="REF-STUCK", description="Parking", amount_minor=500,
            currency="EUR", nonce="nonce-stuck-00000001", key_id=key,
            issued_at=NOW - timedelta(minutes=21),
            expires_at=NOW - timedelta(minutes=19), status="paying",
            scanned_at=NOW - timedelta(minutes=20),
        ))
        await session.commit()
    async with SessionLocal() as session:
        org = await session.get(Organisation, a["org_id"])
        org.logo_image = b"12345"
        user = await session.get(User, a["user_id"])
        user.is_operator = True
        session.add_all([
            SecurityEvent(id=new_id(), organisation_id=a["org_id"],
                          type="repeated_scan", created_at=NOW - timedelta(hours=2)),
            SecurityEvent(id=new_id(), organisation_id=a["org_id"],
                          type="repeated_scan", created_at=NOW - timedelta(hours=1)),
            SecurityEvent(id=new_id(), organisation_id=a["org_id"],
                          type="expired_code", created_at=NOW - timedelta(days=2)),
            Invitation(id=new_id(), organisation_id=a["org_id"],
                       email="new@example.test", role="viewer",
                       token_hash=b"t" * 32, invited_by=a["user_id"],
                       expires_at=NOW + timedelta(days=3)),
            Invitation(id=new_id(), organisation_id=a["org_id"],
                       email="old@example.test", role="viewer",
                       token_hash=b"u" * 32, invited_by=a["user_id"],
                       expires_at=NOW - timedelta(days=1)),
            AuditLog(id=new_id(), organisation_id=a["org_id"],
                     actor_user_id=a["user_id"], action="kiosk.created",
                     created_at=NOW - timedelta(days=1)),
        ])
        await session.commit()

    report = await _collect()
    row = _row(report, a["org_id"])
    assert (row.total_kiosks, row.disabled_kiosks, row.revoked_kiosks) == (4, 1, 1)
    assert row.stale_kiosks == 1
    assert row.members_by_role == {"owner": 1}
    assert row.pending_invites == 1  # expired invite does not count
    assert row.top_security_type == "repeated_scan" and row.top_security_count == 2
    assert row.last_security_at is not None and row.last_paid_at is not None
    assert row.storage_bytes == 15  # 10 background + 5 logo
    assert row.audit_actions_30d == 1
    assert row.signing_key_age_days(NOW) is not None
    assert report.totals.stale_kiosks == 1
    assert report.totals.security_events_7d == 3
    assert report.totals.pending_invites == 1
    assert row.stuck_paying == 1 and report.totals.stuck_paying == 1
    assert report.totals.organisations_by_status == {"active": 1}
    assert report.totals.organisations_by_plan == {"free": 1}

    await signin(client, "ops@example.test")
    page = await client.get("/ops")
    assert page.status_code == 200
    assert "Needs attention" in page.text
    assert "not seen 7+ days" in page.text and "pending invites" in page.text
    assert "decline rate" not in page.text.lower()
    # Privacy: no invitee email, no payment ref on the operator page.
    assert "new@example.test" not in page.text
    assert "REF-" not in page.text


async def test_no_code_limit_is_proposed_or_enforced(client):
    a = await make_org(email="a@example.test", org_name="Alpha, UAB")
    kiosk, key = await _kiosk(a["org_id"], last_seen_at=NOW)
    for _ in range(85):
        await _code(a["org_id"], kiosk, key, status="expired")
    row = _row(await _collect(), a["org_id"])
    assert row.codes_this_month == 85
    assert row.codes_limit is None
    assert not row.over_plan_limit

    for _ in range(20):
        await _code(a["org_id"], kiosk, key, status="expired")
    report = await _collect()
    row = _row(report, a["org_id"])
    assert row.codes_this_month == 105 and row.codes_limit is None
    assert not row.over_plan_limit
    assert report.totals.over_limit_organisations == 0
    assert report.totals.near_proposed_limit_organisations == 0
    assert report.totals.codes_this_month == 105


async def test_dormant_and_search(client):
    old = await make_org(email="old@example.test", org_name="Old Shop, UAB")
    new = await make_org(email="new@example.test", org_name="New Shop, UAB")
    async with SessionLocal() as session:
        org = await session.get(Organisation, old["org_id"])
        org.created_at = NOW - timedelta(days=90)
        await session.commit()
    report = await _collect()
    assert _row(report, old["org_id"]).is_dormant(NOW)
    assert not _row(report, new["org_id"]).is_dormant(NOW)  # too new
    assert report.totals.dormant_organisations == 1
    found = await _collect(search="old shop")
    assert [r.organisation_id for r in found.rows] == [old["org_id"]]
    # Totals still describe the whole platform, not the search result.
    assert found.totals.organisations == 2
