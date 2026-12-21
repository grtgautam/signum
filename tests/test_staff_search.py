"""Staff search: POST, exact plate, approved total, duplicate banner."""

from datetime import datetime, timedelta, timezone

from conftest import csrf, make_org, signin

from app.db import SessionLocal
from app.ids import new_id
from app.models import Kiosk, Location, Organisation, PaymentRequest, Transaction
from sqlalchemy import select


async def test_staff_search_post_plate_totals_and_duplicate_banner(client):
    info = await make_org()
    async with SessionLocal() as session:
        org = await session.get(Organisation, info["org_id"])
        location = (
            await session.execute(
                select(Location).where(Location.organisation_id == info["org_id"])
            )
        ).scalars().first()
        kiosk = Kiosk(
            id=new_id(), location_id=location.id, organisation_id=info["org_id"],
            name="Parking", secret_hash=b"x" * 32, status="active",
            context_type="parking_plate", context_label="Vehicle plate",
        )
        session.add(kiosk)
        await session.flush()
        now = datetime.now(timezone.utc)
        for amount in (500, 250):
            row = PaymentRequest(
                id=new_id(), organisation_id=info["org_id"], kiosk_id=kiosk.id,
                ref=new_id(), amount_minor=amount, currency="EUR",
                nonce=new_id() + new_id(), key_id=org.signing_key_id,
                issued_at=now, expires_at=now + timedelta(seconds=90),
                status="paid", context_type="parking_plate",
                context_label="Vehicle plate", context_value="ABC123",
            )
            session.add(row)
            await session.flush()
            session.add(Transaction(
                id=new_id(), payment_request_id=row.id, reference=new_id(),
                status="approved", amount_minor=amount, created_at=now,
            ))
        await session.commit()

    await signin(client, info["email"])
    page = await client.get("/app/transactions")
    assert 'method="post" action="/app/transactions"' in page.text
    result = await client.post(
        "/app/transactions",
        data={"q": "abc 123", "status": "", "location": "", "csrf": csrf(page.text)},
    )
    assert result.status_code == 200
    assert "2 approved payments" not in result.text  # different amounts: no duplicate warning
    assert "2 approved" in result.text
    assert "7.50" in result.text
