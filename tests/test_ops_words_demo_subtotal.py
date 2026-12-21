"""Ops wording honesty: demo subtotal, consistent totals, no false labels.

Demo activity is shown in its own subtotal instead of vanishing from zero
totals; kiosk and security totals use the same non-demo population as the
money totals; the funnel is counts only; proposed paid plans are labels,
not paying customers; pricing features are not gated and retention/support
are proposals; search never filters the totals; the privacy page does not
promise a delete/anonymise function that does not exist.
"""

import itertools
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from conftest import make_org, signin

from app.db import SessionLocal
from app.ids import new_id
from app.models import (
    Kiosk, Location, Organisation, PaymentRequest, SecurityEvent, Transaction,
    User,
)
from app.services import ops_metrics, plans

_counter = itertools.count(1)
NOW = datetime.now(timezone.utc)


async def _kiosk(org_id):
    n = next(_counter)
    async with SessionLocal() as session:
        location = (
            await session.execute(
                select(Location).where(Location.organisation_id == org_id)
            )
        ).scalars().first()
        kiosk = Kiosk(
            id=new_id(), location_id=location.id, organisation_id=org_id,
            name=f"Kiosk {n}", secret_hash=b"x" * 32, status="active",
            last_seen_at=NOW,
        )
        session.add(kiosk)
        await session.commit()
        org = await session.get(Organisation, org_id)
        return kiosk.id, org.signing_key_id


async def _paid_code(org_id, kiosk_id, key_id, amount=500):
    n = next(_counter)
    async with SessionLocal() as session:
        request = PaymentRequest(
            id=new_id(), organisation_id=org_id, kiosk_id=kiosk_id,
            ref=f"REF-{n:05d}", description="Parking", amount_minor=amount,
            currency="EUR", nonce=f"nonce-{n:020d}", key_id=key_id,
            issued_at=NOW, expires_at=NOW + timedelta(seconds=90),
            status="paid", scanned_at=NOW,
        )
        session.add(request)
        await session.flush()
        session.add(Transaction(
            id=new_id(), payment_request_id=request.id, reference=f"TX-{n:05d}",
            status="approved", amount_minor=amount, created_at=NOW,
        ))
        await session.commit()


async def _collect(search=""):
    async with SessionLocal() as session:
        return await ops_metrics.collect(session, now=NOW, search=search)


async def test_demo_subtotal_separate_and_totals_consistent(client):
    real = await make_org(email="ops@example.test", org_name="Real, UAB")
    demo = await make_org(email="demo@example.test", org_name="Demo, UAB")
    real_kiosk, real_key = await _kiosk(real["org_id"])
    demo_kiosk, demo_key = await _kiosk(demo["org_id"])
    await _kiosk(demo["org_id"])  # second demo kiosk
    await _paid_code(real["org_id"], real_kiosk, real_key, amount=1000)
    await _paid_code(demo["org_id"], demo_kiosk, demo_key, amount=450)
    async with SessionLocal() as session:
        org = await session.get(Organisation, demo["org_id"])
        org.is_demo = True
        org.plan = "pro"  # demo plan label must not enter platform counts
        real_org = await session.get(Organisation, real["org_id"])
        real_org.plan = "pro"
        user = await session.get(User, real["user_id"])
        user.is_operator = True
        session.add_all([
            SecurityEvent(id=new_id(), organisation_id=real["org_id"],
                          type="code_replay", created_at=NOW),
            SecurityEvent(id=new_id(), organisation_id=demo["org_id"],
                          type="code_replay", created_at=NOW),
            SecurityEvent(id=new_id(), organisation_id=None,
                          type="kiosk_auth_failed", created_at=NOW),
            SecurityEvent(id=new_id(), organisation_id=demo["org_id"],
                          type="bad_signature", created_at=NOW),
        ])
        await session.commit()

    report = await _collect()
    # Money, funnel, kiosks and security all describe the same non-demo
    # population; demo is a separate subtotal; unattributed is separate.
    assert report.totals.organisations == 1
    assert report.totals.approved_volume_minor == 1000
    assert (report.totals.issued, report.totals.paid) == (1, 1)
    assert report.totals.total_kiosks == 1
    assert report.totals.active_kiosks == 1
    assert report.totals.security_events == 1
    assert report.totals.security_events_7d == 1
    assert report.totals.unattributed_security_events == 2
    assert report.totals.unattributed_security_events_7d == 2
    assert report.totals.proposed_paid_plan_organisations == 1
    assert report.demo_totals.organisations == 1
    assert report.demo_totals.approved_volume_minor == 450
    assert (report.demo_totals.issued, report.demo_totals.paid) == (1, 1)
    assert report.demo_totals.total_kiosks == 2
    assert report.demo_totals.security_events == 1
    assert report.demo_totals.security_events_7d == 1
    assert report.demo_totals.proposed_paid_plan_organisations == 1
    assert report.demo_totals.estimated_subscription_minor == 1500

    await signin(client, "ops@example.test")
    page = await client.get("/ops")
    assert page.status_code == 200
    text = page.text
    assert "Demo subtotal (seed data, excluded from the non-demo totals above)" in text
    assert "Kiosks enrolled (non-demo)" in text
    assert "Plan label only; no billing is connected." in text
    assert "upgrade candidate" not in text.lower()
    assert "% conversion" not in text
    assert "no conversion percentage" in text
    # Privacy wording matches the named organisation aggregates actually shown.
    assert "named organisation aggregates" in text
    assert "no payer data" in text
    # Pricing: agreed proposal only, no invented feature promises.
    assert "Pricing proposal, in full" in text
    assert "All current features work on every plan label." in text
    assert "SLA" not in text and "overage" not in text.lower()
    assert "Longer data retention" not in text and "Priority support" not in text
    assert "Codes/month" not in text

    # Search filters rows only; totals stay unfiltered and say so.
    found = await client.get("/ops?q=real")
    assert "totals above are unfiltered" in found.text
    assert "Demo, UAB" not in found.text
    empty = await client.get("/ops?q=no-such-org")
    assert "No organisation matches this search" in empty.text
    assert "unfiltered" in empty.text
    searched = await _collect(search="real")
    assert searched.totals.organisations == 1
    assert searched.demo_totals.organisations == 1


def test_pricing_feature_words_are_not_false():
    features = " ".join(
        feature for plan in plans.PLANS.values() for feature in plan.features
    )
    assert "CSV export" in features and "Audit log" in features
    assert "SLA" not in features and "retention" not in features.lower()
    assert "overage" not in features.lower()
    assert "per kiosk" not in features.lower() and "total" not in features.lower()
    assert "most popular" not in features.lower()


async def test_privacy_page_does_not_promise_deletion(client):
    page = await client.get("/privacy")
    assert page.status_code == 200
    assert "ask the operator to delete or anonymise" not in page.text
    assert "no delete or anonymise function" in page.text
    assert "cannot promise" in page.text
