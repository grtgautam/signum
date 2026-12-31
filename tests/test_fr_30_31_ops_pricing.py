"""FR-30/FR-31: /ops per-organisation aggregates and the pricing proposal.

The gateway is simulated, so the page must say "Approved volume
(simulated)", never revenue, and plans must stay a proposal: no billing,
no enforced limits. Aggregates plus estate metadata: no references, descriptions,
addresses or tenant staff emails may reach the operator page.
"""

import itertools
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from conftest import csrf, make_org, signin

from app.db import SessionLocal
from app.ids import new_id
from app.models import (
    AuditLog, Kiosk, Location, Organisation, PaymentRequest, SecurityEvent,
    Transaction, User,
)
from app.services import ops_metrics, plans

_counter = itertools.count(1)
NOW = datetime.now(timezone.utc)


async def _kiosk_and_key(org_id, *, status="active", name=None, location_id=None):
    n = next(_counter)
    async with SessionLocal() as session:
        org = await session.get(Organisation, org_id)
        if location_id is None:
            location = (
                await session.execute(
                    select(Location).where(Location.organisation_id == org_id)
                )
            ).scalars().first()
            location_id = location.id
        kiosk = Kiosk(
            id=new_id(), location_id=location_id, organisation_id=org_id,
            name=name or f"Kiosk {n}", secret_hash=b"x" * 32, status=status,
        )
        session.add(kiosk)
        await session.commit()
        return kiosk.id, org.signing_key_id


async def _seed(org_id, kiosk_id, key_id, *, amount=500, currency="EUR",
                status="paid", issued_at=None, scanned_at=None,
                tx_status="approved", tx_at=None, description="Parking, 1 hour"):
    """One payment request and, unless tx_status is None, its transaction."""
    n = next(_counter)
    issued_at = issued_at or (NOW - timedelta(hours=2))
    async with SessionLocal() as session:
        request = PaymentRequest(
            id=new_id(), organisation_id=org_id, kiosk_id=kiosk_id,
            ref=f"REF-{n:05d}", description=description,
            amount_minor=amount, currency=currency, nonce=f"nonce-{n:020d}",
            key_id=key_id, issued_at=issued_at,
            expires_at=issued_at + timedelta(seconds=90), status=status,
            scanned_at=scanned_at,
        )
        session.add(request)
        await session.flush()
        if tx_status is not None:
            session.add(Transaction(
                id=new_id(), payment_request_id=request.id,
                reference=f"TX-{n:05d}", status=tx_status,
                amount_minor=amount, created_at=tx_at or issued_at,
            ))
        await session.commit()
        return request.ref


async def _make_operator(org):
    async with SessionLocal() as session:
        user = await session.get(User, org["user_id"])
        user.is_operator = True
        await session.commit()


async def _collect(window="30d", sort="volume", now=None):
    async with SessionLocal() as session:
        return await ops_metrics.collect(session, window=window, sort=sort, now=now)


def _row(report, org_id):
    return next(r for r in report.rows if r.organisation_id == org_id)


async def test_two_orgs_aggregates_do_not_bleed(client):
    a = await make_org(email="a@example.test", org_name="Alpha, UAB")
    b = await make_org(email="b@example.test", org_name="Beta, UAB")
    a_kiosk, a_key = await _kiosk_and_key(a["org_id"])
    b_kiosk, b_key = await _kiosk_and_key(b["org_id"])
    await _seed(a["org_id"], a_kiosk, a_key, amount=1000,
                scanned_at=NOW - timedelta(hours=2))
    await _seed(a["org_id"], a_kiosk, a_key, amount=500, status="expired",
                tx_status=None)
    await _seed(b["org_id"], b_kiosk, b_key, amount=700,
                scanned_at=NOW - timedelta(hours=2))
    async with SessionLocal() as session:
        session.add(SecurityEvent(
            id=new_id(), organisation_id=a["org_id"], type="code_replay",
            created_at=NOW - timedelta(hours=1),
        ))
        await session.commit()

    report = await _collect()
    row_a, row_b = _row(report, a["org_id"]), _row(report, b["org_id"])
    assert row_a.approved_volume_minor == 1000 and row_a.approved_count == 1
    assert row_a.average_ticket_minor == 1000
    assert (row_a.issued, row_a.scanned, row_a.paid, row_a.expired) == (2, 1, 1, 1)
    assert not hasattr(row_a, 'conversion_rate')  # counts only, no %
    assert row_a.security_events == 1
    assert row_a.active_kiosks == 1 and row_a.active_locations == 1
    assert row_a.active_members == 1
    assert row_a.last_activity_at is not None
    assert row_b.approved_volume_minor == 700 and row_b.issued == 1
    assert row_b.security_events == 0 and row_b.expired == 0
    assert report.totals.approved_volume_minor == 1700
    assert report.totals.organisations == 2
    assert report.totals.security_events == 1
    assert report.totals.unattributed_security_events == 0
    # Default sort is by approved volume, biggest first.
    assert [r.organisation_id for r in report.rows] == [a["org_id"], b["org_id"]]

    await _make_operator(a)
    await signin(client, "a@example.test")
    page = await client.get("/ops?window=30d")
    assert page.status_code == 200
    assert "Approved volume (non-demo, test gateway)" in page.text
    assert "test gateway" in page.text.lower()
    assert "no conversion percentage" in page.text and "% conversion" not in page.text
    assert "10.00" in page.text and "7.00" in page.text
    assert "no billing" in page.text.lower()


async def test_declines_are_excluded_from_approved_volume(client):
    a = await make_org()
    kiosk, key = await _kiosk_and_key(a["org_id"])
    await _seed(a["org_id"], kiosk, key, amount=1000)
    await _seed(a["org_id"], kiosk, key, amount=900, status="declined",
                tx_status="declined", scanned_at=NOW - timedelta(hours=2))

    row = _row(await _collect(), a["org_id"])
    assert row.approved_volume_minor == 1000
    assert row.approved_count == 1 and row.declined_count == 1
    assert row.decline_rate == 0.5
    # A declined code was scanned, so the funnel counts it as scanned.
    assert (row.issued, row.scanned, row.paid) == (2, 2, 1)


async def test_expired_funnel_counts_unscanned_codes_past_expiry(client):
    a = await make_org()
    kiosk, key = await _kiosk_and_key(a["org_id"])
    fixed_now = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
    # Nobody scanned it, so it never left issued status, but its 90 seconds
    # ran out long ago: the funnel must still call it expired.
    await _seed(a["org_id"], kiosk, key, status="issued", tx_status=None,
                issued_at=fixed_now - timedelta(hours=2))
    # Expiry exactly at now counts too (expires_at <= now).
    await _seed(a["org_id"], kiosk, key, status="issued", tx_status=None,
                issued_at=fixed_now - timedelta(seconds=90))
    await _seed(a["org_id"], kiosk, key, status="expired", tx_status=None,
                issued_at=fixed_now - timedelta(hours=3))
    # Still inside its 90 seconds: issued, not expired.
    await _seed(a["org_id"], kiosk, key, status="issued", tx_status=None,
                issued_at=fixed_now - timedelta(seconds=30))
    await _seed(a["org_id"], kiosk, key, status="paid",
                issued_at=fixed_now - timedelta(hours=2),
                tx_at=fixed_now - timedelta(hours=2))

    row = _row(await _collect("30d", now=fixed_now), a["org_id"])
    assert (row.issued, row.paid, row.expired) == (5, 1, 3)


async def test_bad_signature_events_are_unattributed_not_the_claimed_org(client):
    a = await make_org(email="ops@example.test")
    verified_at = NOW - timedelta(hours=2)
    async with SessionLocal() as session:
        session.add_all([
            # Attributed: verified after the signature check.
            SecurityEvent(id=new_id(), organisation_id=a["org_id"],
                          type="code_replay", created_at=verified_at),
            # Forged claim: the organisation comes from a payload whose
            # signature failed, so it must not count against this tenant
            # or move its last activity, even though it is the newest.
            SecurityEvent(id=new_id(), organisation_id=a["org_id"],
                          type="bad_signature",
                          created_at=NOW - timedelta(minutes=10)),
            # No organisation at all: also unattributed.
            SecurityEvent(id=new_id(), organisation_id=None,
                          type="bad_signature",
                          created_at=NOW - timedelta(minutes=5)),
            SecurityEvent(id=new_id(), organisation_id=None,
                          type="kiosk_auth_failed",
                          created_at=NOW - timedelta(minutes=4)),
            # Future-dated: outside every window and not last activity.
            SecurityEvent(id=new_id(), organisation_id=a["org_id"],
                          type="code_replay",
                          created_at=NOW + timedelta(days=1)),
        ])
        await session.commit()

    report = await _collect("all", now=NOW)
    row = _row(report, a["org_id"])
    assert row.security_events == 1
    assert row.last_activity_at == verified_at
    # Three-way split: attributed non-demo in totals, unattributed
    # (null organisation plus all bad_signature) separate, demo separate.
    # The three sum to every event in the window; none contains another.
    assert report.totals.unattributed_security_events == 3
    assert report.totals.security_events == 1
    assert report.demo_totals.security_events == 0

    await _make_operator(a)
    await signin(client, "ops@example.test")
    page = await client.get("/ops?window=all")
    assert "unattributed" in page.text.lower()
    assert "non-demo" in page.text.lower()


async def test_zero_org_has_zeros_and_no_rates(client):
    a = await make_org()
    row = _row(await _collect(), a["org_id"])
    assert row.plan == "free"
    assert row.approved_volume_minor == 0 and row.approved_count == 0
    assert row.average_ticket_minor is None
    assert row.decline_rate is None and not hasattr(row, 'conversion_rate')
    assert (row.issued, row.scanned, row.paid, row.expired) == (0, 0, 0, 0)
    assert row.active_kiosks == 0 and row.billable_kiosks == 0
    assert row.estimated_subscription_minor == 0
    assert row.last_activity_at is None

    await _make_operator(a)
    await signin(client)
    page = await client.get("/ops")
    assert page.status_code == 200 and "€0.00" in page.text


async def test_window_boundary_today_is_a_vilnius_day(client):
    a = await make_org()
    kiosk, key = await _kiosk_and_key(a["org_id"])
    # 12:00 UTC is 14:00 in Vilnius in December, so today starts 22:00 UTC
    # the previous day.
    fixed_now = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
    start = ops_metrics.window_start("today", fixed_now)
    assert start == datetime(2026, 12, 18, 22, 0, tzinfo=timezone.utc)

    await _seed(a["org_id"], kiosk, key, amount=100,
                issued_at=start, tx_at=start)
    await _seed(a["org_id"], kiosk, key, amount=200,
                issued_at=start - timedelta(seconds=1),
                tx_at=start - timedelta(seconds=1))
    await _seed(a["org_id"], kiosk, key, amount=400,
                issued_at=fixed_now - timedelta(days=40),
                tx_at=fixed_now - timedelta(days=40))
    # Future-dated rows are outside every window, all time included.
    await _seed(a["org_id"], kiosk, key, amount=800,
                issued_at=fixed_now + timedelta(days=1),
                tx_at=fixed_now + timedelta(days=1))

    today = _row(await _collect("today", now=fixed_now), a["org_id"])
    assert today.approved_volume_minor == 100 and today.issued == 1
    week = _row(await _collect("7d", now=fixed_now), a["org_id"])
    assert week.approved_volume_minor == 300 and week.issued == 2
    month = _row(await _collect("30d", now=fixed_now), a["org_id"])
    assert month.approved_volume_minor == 300
    everything = _row(await _collect("all", now=fixed_now), a["org_id"])
    assert everything.approved_volume_minor == 700 and everything.issued == 3
    # An unknown window or sort falls back instead of failing.
    fallback = await _collect("nonsense", sort="nonsense", now=fixed_now)
    assert fallback.window == "30d" and fallback.sort == "volume"
    assert ops_metrics.WINDOW_LABELS["7d"] == "Last 7 days"
    assert ops_metrics.WINDOW_LABELS["30d"] == "Last 30 days"
    assert ops_metrics.SORT_LABELS["volume"] == "EUR volume"


async def test_mixed_currencies_are_never_summed(client):
    a = await make_org()
    kiosk, key = await _kiosk_and_key(a["org_id"])
    await _seed(a["org_id"], kiosk, key, amount=1000, currency="EUR")
    await _seed(a["org_id"], kiosk, key, amount=2000, currency="USD")
    await _seed(a["org_id"], kiosk, key, amount=300, currency="USD",
                status="declined", tx_status="declined")

    report = await _collect()
    row = _row(report, a["org_id"])
    assert row.approved_volume_minor == 1000  # euro only, USD not added
    assert row.approved_count == 2 and row.approved_eur_count == 1
    assert row.average_ticket_minor == 1000
    assert row.other_currencies["USD"].approved_volume_minor == 2000
    assert row.other_currencies["USD"].declined_count == 1
    assert report.totals.approved_volume_minor == 1000
    assert report.totals.other_currencies["USD"].approved_volume_minor == 2000

    await _make_operator(a)
    await signin(client)
    page = await client.get("/ops?window=all")
    assert "20.00 USD" in page.text and "shown separately" in page.text
    # The count beside the EUR volume/average is the EUR count, on the
    # platform card and the organisation row; the all-currency count is
    # shown only with its label.
    assert page.text.count("2 approved (all currencies)") == 2
    assert "approved payment" in page.text.lower()
    assert "Last 7 days" in page.text and "Last 30 days" in page.text
    assert "named organisation totals only" in page.text


async def test_plan_change_needs_csrf_and_is_audited(client):
    a = await make_org(email="ops@example.test")
    b = await make_org(email="b@example.test", org_name="Beta, UAB")
    await _make_operator(a)
    await signin(client, "ops@example.test")
    page = await client.get("/ops")
    token = csrf(page.text)
    url = f"/ops/organisations/{b['org_id']}/plan"

    refused = await client.post(url, data={"plan": "pro"})
    assert refused.status_code == 400
    invalid = await client.post(url, data={"plan": "gold", "csrf": token})
    assert invalid.status_code == 400

    changed = await client.post(url, data={"plan": "pro", "csrf": token})
    assert changed.status_code == 303
    async with SessionLocal() as session:
        org = await session.get(Organisation, b["org_id"])
        assert org.plan == "pro"
        rows = (
            await session.execute(
                select(AuditLog).where(AuditLog.action == "ops.plan_changed")
            )
        ).scalars().all()
    assert len(rows) == 1
    assert rows[0].organisation_id is None  # a platform row
    assert rows[0].actor_user_id == a["user_id"]
    # Transition first, then the organisation id, then the name.
    assert rows[0].target.startswith(f"free -> pro · {b['org_id']} · ")

    # Saving the plan it already has is a no-op: no second audit row.
    noop = await client.post(url, data={"plan": "pro", "csrf": token})
    assert noop.status_code == 303
    async with SessionLocal() as session:
        rows = (
            await session.execute(
                select(AuditLog).where(AuditLog.action == "ops.plan_changed")
            )
        ).scalars().all()
    assert len(rows) == 1

    page = await client.get("/ops")
    assert "Changed plan label" in page.text and "Pro" in page.text


async def test_plan_audit_target_survives_a_long_org_name(client):
    a = await make_org(email="ops@example.test")
    # The longest name registration allows. Audit targets truncate at 120
    # characters, so the transition and id must come before the name.
    b = await make_org(email="b@example.test", org_name="B" * 120)
    await _make_operator(a)
    await signin(client, "ops@example.test")
    token = csrf((await client.get("/ops")).text)
    changed = await client.post(
        f"/ops/organisations/{b['org_id']}/plan",
        data={"plan": "business", "csrf": token},
    )
    assert changed.status_code == 303
    async with SessionLocal() as session:
        rows = (
            await session.execute(
                select(AuditLog).where(AuditLog.action == "ops.plan_changed")
            )
        ).scalars().all()
    assert len(rows) == 1
    assert len(rows[0].target) <= 120
    assert rows[0].target.startswith(f"free -> business · {b['org_id']} · BBB")


async def test_ops_page_shows_no_sensitive_fields(client):
    a = await make_org(email="ops@example.test", org_name="Alpha, UAB")
    b = await make_org(email="staff-secret@example.test", org_name="Beta, UAB")
    kiosk, key = await _kiosk_and_key(b["org_id"])
    ref = await _seed(
        b["org_id"], kiosk, key, amount=500,
        description="Plate ABC123 secret context",
    )
    async with SessionLocal() as session:
        session.add(SecurityEvent(
            id=new_id(), organisation_id=b["org_id"], type="code_replay",
            source_ip="203.0.113.9", created_at=NOW,
        ))
        await session.commit()

    await _make_operator(a)
    await signin(client, "ops@example.test")
    page = await client.get("/ops?window=all")
    assert page.status_code == 200
    assert "Beta, UAB" in page.text  # the aggregate row itself is shown
    for secret in (ref, "Plate ABC123", "secret context", "203.0.113.9",
                   "staff-secret@example.test"):
        assert secret not in page.text


async def test_non_operator_is_denied(client):
    a = await make_org(email="owner@example.test")
    b = await make_org(email="other@example.test", org_name="Beta, UAB")
    await signin(client, "other@example.test")
    assert (await client.get("/ops")).status_code == 403
    page = await client.get("/app")
    token = csrf(page.text)
    refused = await client.post(
        f"/ops/organisations/{a['org_id']}/plan",
        data={"plan": "business", "csrf": token},
    )
    assert refused.status_code == 403
    async with SessionLocal() as session:
        org = await session.get(Organisation, a["org_id"])
        assert org.plan == "free"
    assert b["org_id"] != a["org_id"]


async def test_pricing_calculation_is_per_billable_kiosk(client):
    # Estate pricing: base includes 1 location + 1 kiosk, extras per
    # additional kiosk/location in the estimate. Free is 1 location + 1 kiosk.
    assert plans.estimated_monthly_minor("free", 1, 1) == 0
    assert plans.estimated_monthly_minor("free", 5, 3) == 0
    assert plans.estimated_monthly_minor("pro", 1, 1) == 900
    assert plans.estimated_monthly_minor("pro", 2, 1) == 1500  # 9 + 6
    assert plans.estimated_monthly_minor("pro", 2, 3) == 2300  # 9+6+2x4
    assert plans.estimated_monthly_minor("business", 3, 2) == 5100  # 19+2x12+8
    assert plans.estimated_monthly_minor("pro", 0, 1) == 0
    assert plans.estimated_monthly_minor("pro", 2, 0) == 0
    assert plans.is_valid_plan("pro") and not plans.is_valid_plan("gold")
    # No code limit is proposed or enforced on any plan label.
    for plan in plans.PLANS.values():
        assert not hasattr(plan, "codes_per_month")
        assert not hasattr(plan, "codes_limit_text")

    a = await make_org()
    await _kiosk_and_key(a["org_id"])
    await _kiosk_and_key(a["org_id"])
    await _kiosk_and_key(a["org_id"], status="disabled")  # not billed
    async with SessionLocal() as session:
        org = await session.get(Organisation, a["org_id"])
        org.plan = "pro"
        await session.commit()

    row = _row(await _collect(), a["org_id"])
    assert row.active_kiosks == 2 and row.billable_kiosks == 2
    assert row.billable_locations == 1
    assert row.estimated_subscription_minor == 1500  # base 9 + 1 extra kiosk 6


async def test_estimate_needs_active_kiosk_location_and_organisation(client):
    a = await make_org(email="ops@example.test", org_name="Alpha, UAB")
    b = await make_org(email="b@example.test", org_name="Beta, UAB")
    await _kiosk_and_key(a["org_id"])  # active kiosk, active location: billable
    async with SessionLocal() as session:
        closed = Location(
            id=new_id(), organisation_id=a["org_id"], name="Closed site",
            status="inactive",
        )
        session.add(closed)
        await session.commit()
        closed_id = closed.id
    # Active kiosk, but its location is inactive: shown active, not billed.
    await _kiosk_and_key(a["org_id"], location_id=closed_id)
    await _kiosk_and_key(b["org_id"])  # active kiosk and location...
    async with SessionLocal() as session:
        for org_id in (a["org_id"], b["org_id"]):
            org = await session.get(Organisation, org_id)
            org.plan = "pro"
        # ...but Beta is suspended, so its kiosk is not billed either.
        beta = await session.get(Organisation, b["org_id"])
        beta.status = "suspended"
        await session.commit()

    report = await _collect()
    row_a, row_b = _row(report, a["org_id"]), _row(report, b["org_id"])
    assert row_a.active_kiosks == 2 and row_a.billable_kiosks == 1
    assert row_a.active_locations == 1
    assert row_a.estimated_subscription_minor == 900
    assert row_b.active_kiosks == 1 and row_b.billable_kiosks == 0
    assert row_b.estimated_subscription_minor == 0
    assert report.totals.active_kiosks == 3
    assert report.totals.billable_kiosks == 1
    assert report.totals.estimated_subscription_minor == 900

    await _make_operator(a)
    await signin(client, "ops@example.test")
    page = await client.get("/ops")
    assert "1 kiosk in the estimate" in page.text
    assert "1 kiosks in the estimate" not in page.text
    assert "before VAT" in page.text and "proposal" in page.text.lower()
    assert "annual billing" not in page.text and "overage" not in page.text.lower()
    assert "100 total" not in page.text and "1,000 per kiosk" not in page.text
    assert "€9.00" in page.text and "€19.00" in page.text and "€6.00" in page.text


async def test_sort_by_name_and_activity(client):
    a = await make_org(email="a@example.test", org_name="Zeta, UAB")
    b = await make_org(email="b@example.test", org_name="Alpha, UAB")
    a_kiosk, a_key = await _kiosk_and_key(a["org_id"])
    b_kiosk, b_key = await _kiosk_and_key(b["org_id"])
    await _seed(a["org_id"], a_kiosk, a_key,
                issued_at=NOW - timedelta(days=1), tx_at=NOW - timedelta(days=1))
    await _seed(b["org_id"], b_kiosk, b_key,
                issued_at=NOW - timedelta(hours=1), tx_at=NOW - timedelta(hours=1))

    by_name = await _collect(sort="name")
    assert [r.name for r in by_name.rows] == ["Alpha, UAB", "Zeta, UAB"]
    by_activity = await _collect(sort="activity")
    assert [r.name for r in by_activity.rows] == ["Alpha, UAB", "Zeta, UAB"]


async def test_suspend_and_reactivate_still_work(client):
    a = await make_org(email="ops@example.test")
    await _make_operator(a)
    await signin(client, "ops@example.test")
    token = csrf((await client.get("/ops")).text)
    suspended = await client.post(
        f"/ops/organisations/{a['org_id']}/suspend", data={"csrf": token}
    )
    assert suspended.status_code == 303
    reactivated = await client.post(
        f"/ops/organisations/{a['org_id']}/reactivate", data={"csrf": token}
    )
    assert reactivated.status_code == 303
    async with SessionLocal() as session:
        org = await session.get(Organisation, a["org_id"])
        assert org.status == "active" and org.plan == "free"
