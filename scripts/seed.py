"""Demo data for the defence.

Two organisations, two locations each, three kiosks, one owner, two managers and
one viewer per organisation, a handful of paid, expired and refused requests, and
security events of several types.

    python scripts/seed.py
"""

import asyncio
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from app import access  # noqa: E402
from app.db import SessionLocal  # noqa: E402
from app.ids import new_id, ref, token  # noqa: E402
from app.models import (  # noqa: E402
    Invitation, InvitationLocation, Kiosk, Location, Membership, MembershipLocation, User,
)
from app.security import passwords  # noqa: E402
from app.services import events, kiosks, orgs, payments  # noqa: E402
from app.services.kiosks import KioskAuth  # noqa: E402
from app.settings import get_settings  # noqa: E402

PASSWORD = "correct horse battery staple"


async def add_location(session, org_id: str, name: str, address: str | None = None) -> Location:
    location = Location(id=new_id(), organisation_id=org_id, name=name, address=address)
    session.add(location)
    await session.commit()
    return location


async def add_member(session, org_id: str, email: str, role: str, location_ids: list[str]):
    user = User(id=new_id(), email=email, password_hash=passwords.hash_password(PASSWORD))
    session.add(user)
    await session.flush()
    membership = Membership(id=new_id(), organisation_id=org_id, user_id=user.id, role=role)
    session.add(membership)
    await session.flush()
    for location_id in location_ids:
        session.add(MembershipLocation(membership_id=membership.id, location_id=location_id))
    await session.commit()
    return user


async def issue(session, kiosk: Kiosk, location: Location, organisation, amount: int,
                description: str):
    auth = KioskAuth(kiosk=kiosk, location=location, organisation=organisation)
    return await payments.issue(
        session, auth, amount_minor=amount, currency="EUR", description=description,
        settings=get_settings(),
    )


async def scan_and_pay(session, issued, ip="203.0.113.10"):
    token = issued.address.split("/pay/", 1)[1]
    payload_b64, signature_b64 = token.rsplit(".", 1)
    outcome = await payments.open_address(
        session, payload_b64=payload_b64, signature_b64=signature_b64, source_ip=ip,
        settings=get_settings(),
    )
    if isinstance(outcome, payments.Accepted):
        row = (
            await session.execute(
                select(payments.PaymentRequest).where(
                    payments.PaymentRequest.id == outcome.request_id
                )
            )
        ).scalar_one()
        await payments.pay(session, row)
    return outcome


async def reset(session) -> None:
    """The demo database is disposable: start from an empty schema."""
    from sqlalchemy import text

    from app.models import Base

    tables = ", ".join(f'"{name}"' for name in Base.metadata.tables)
    await session.execute(text(f"TRUNCATE {tables} CASCADE"))
    await session.commit()


async def main(force: bool = False) -> None:
    settings = get_settings()
    async with SessionLocal() as session:
        from app.models import Organisation

        existing = (await session.execute(select(Organisation))).scalars().first()
        if existing is not None and not force:
            print("The database already has an organisation; nothing was changed.")
            return
        await reset(session)
        # ---------------------------------------------------------- tenant one
        owner, org = await orgs.register(
            session, org_name="Evertas, UAB", email="owner@evertas.test", password=PASSWORD,
            location_name="Parking, Kaunas", settings=settings,
        )
        parking = (
            await session.execute(select(Location).where(Location.organisation_id == org.id))
        ).scalars().first()
        library = await add_location(session, org.id, "Library, Vilnius", "Gedimino 1")

        ctx = await access.resolve(session, owner, org.id)
        kiosk1, secret1 = await kiosks.enrol(session, ctx, location_id=parking.id, name="Kiosk 1")
        kiosk2, secret2 = await kiosks.enrol(session, ctx, location_id=parking.id, name="Kiosk 2")
        kiosk3, secret3 = await kiosks.enrol(session, ctx, location_id=library.id, name="Kiosk 1")

        # What the screen offers (FR-25): three presets, and a cap on a typed amount.
        kiosk1.amount_presets = [
            {"label": "Parking 1 hour", "amount_minor": 120},
            {"label": "Parking 2 hours", "amount_minor": 200},
            {"label": "Wash and dry", "amount_minor": 350},
        ]
        kiosk1.max_amount_minor = 2000
        kiosk1.background_scene = "cafe"
        await session.commit()

        await add_member(session, org.id, "manager@evertas.test", "manager", [parking.id])
        await add_member(session, org.id, "viewer@evertas.test", "viewer", [parking.id, library.id])

        # ---------------------------------------------------------- tenant two
        owner2, org2 = await orgs.register(
            session, org_name="Krantas, UAB", email="owner@krantas.test", password=PASSWORD,
            location_name="Cafe, Kaunas", settings=settings,
        )
        # The second owner is also the platform operator, so /ops can be shown.
        # A real installation sets this by hand, in the database.
        owner2.is_operator = True
        await session.commit()
        cafe = (
            await session.execute(select(Location).where(Location.organisation_id == org2.id))
        ).scalars().first()
        await add_location(session, org2.id, "Shop, Klaipeda", "Taikos 5")
        ctx2 = await access.resolve(session, owner2, org2.id)
        await kiosks.enrol(session, ctx2, location_id=cafe.id, name="Kiosk 1")
        await add_member(session, org2.id, "manager@krantas.test", "manager", [cafe.id])

        # ---------------------------------------------------------- payments
        paid = await issue(session, kiosk1, parking, org, 500, "Parking, 1 hour")
        await scan_and_pay(session, paid)

        paid2 = await issue(session, kiosk2, parking, org, 250, "Parking, 30 minutes")
        await scan_and_pay(session, paid2, ip="198.51.100.7")

        declined = await issue(session, kiosk1, parking, org, 1200, "decline: card test")
        await scan_and_pay(session, declined)

        # a code that expired without being scanned
        expired = await issue(session, kiosk3, library, org, 300, "Printing")
        now = datetime.now(timezone.utc)
        await session.execute(
            payments.update(payments.PaymentRequest)
            .where(payments.PaymentRequest.id == expired.request.id)
            .values(issued_at=now - timedelta(minutes=10), expires_at=now - timedelta(minutes=9))
        )
        await session.commit()

        # a refused scan: a changed amount, so the signature no longer matches
        from app.security import payload as payload_mod

        target = await issue(session, kiosk1, parking, org, 700, "Parking, 2 hours")
        token_part = target.address.split("/pay/", 1)[1]
        payload_b64, signature_b64 = token_part.rsplit(".", 1)
        changed = payload_mod.b64d(payload_b64).replace(b"|700|", b"|100|")
        await payments.open_address(
            session, payload_b64=payload_mod.b64e(changed), signature_b64=signature_b64,
            source_ip="203.0.113.44", settings=settings,
        )

        # a repeated scan
        repeat = await issue(session, kiosk2, parking, org, 400, "Parking, 45 minutes")
        await scan_and_pay(session, repeat)
        token_part = repeat.address.split("/pay/", 1)[1]
        payload_b64, signature_b64 = token_part.rsplit(".", 1)
        await payments.open_address(
            session, payload_b64=payload_b64, signature_b64=signature_b64,
            source_ip="203.0.113.44", settings=settings,
        )

        # 30 days of approved payments, so the sparkline is real data and not
        # a single spike on the day the demo was seeded.
        from app.models import PaymentRequest, Transaction

        for index in range(24):
            days_ago = (index * 29) // 24
            when = now - timedelta(days=days_ago, hours=index % 7 + 1)
            request_row = PaymentRequest(
                id=new_id(), organisation_id=org.id, kiosk_id=kiosk1.id, ref=ref(),
                description="Parking, 1 hour", amount_minor=250 + (index % 5) * 50,
                currency="EUR", nonce=token(16), signature=b"seed", key_id=org.signing_key_id,
                issued_at=when, expires_at=when + timedelta(seconds=90), status="paid",
            )
            session.add(request_row)
            await session.flush()
            session.add(
                Transaction(
                    id=new_id(), payment_request_id=request_row.id, reference=ref(),
                    status="approved", amount_minor=request_row.amount_minor, created_at=when,
                )
            )
        await session.commit()

        # a few more events so the dashboard has something to show
        for kind in (events.KIOSK_AUTH_FAILED, events.RATE_LIMITED, events.UNKNOWN_CODE):
            await events.log(session, type=kind, organisation_id=org.id,
                             kiosk_id_verified=kiosk1.id, source_ip="203.0.113.99")
        await session.commit()

        # a pending invitation, so the users page has one to show
        invitation = Invitation(
            id=new_id(), organisation_id=org.id, email="newstaff@evertas.test", role="viewer",
            token_hash=orgs.sha256("demo-invitation-token"), invited_by=owner.id,
            expires_at=datetime.now(timezone.utc) + timedelta(days=7),
        )
        session.add(invitation)
        await session.flush()
        session.add(InvitationLocation(invitation_id=invitation.id, location_id=parking.id))
        await session.commit()

    # The landing page calls this tenant. Creating it here means the first
    # visitor does not wait for a demo organisation to be made.
    from app.services import demo as demo_service

    await demo_service.issue(session, settings)

    demo = {
        "base_url": settings.app_base_url,
        "password": PASSWORD,
        "organisations": [{"id": org.id, "name": org.name, "owner": "owner@evertas.test"},
                          {"id": org2.id, "name": org2.name, "owner": "owner@krantas.test"}],
        "kiosks": [
            {"id": kiosk1.id, "secret": secret1, "organisation": org.name, "location": "Parking, Kaunas"},
            {"id": kiosk2.id, "secret": secret2, "organisation": org.name, "location": "Parking, Kaunas"},
            {"id": kiosk3.id, "secret": secret3, "organisation": org.name, "location": "Library, Vilnius"},
        ],
    }
    Path(__file__).resolve().parents[1].joinpath(".demo.json").write_text(
        json.dumps(demo, indent=2), encoding="utf-8"
    )

    print("Seeded.")
    print("  owner@evertas.test   / correct horse battery staple   (Evertas, UAB)")
    print("  manager@evertas.test / correct horse battery staple   (one location)")
    print("  viewer@evertas.test  / correct horse battery staple   (read only)")
    print("  owner@krantas.test   / correct horse battery staple   (Krantas, UAB)")
    print(f"  kiosk 1: {kiosk1.id}  secret {secret1}")
    print(f"  kiosk 2: {kiosk2.id}  secret {secret2}")
    print(f"  kiosk 3: {kiosk3.id}  secret {secret3}")


if __name__ == "__main__":
    import sys

    asyncio.run(main(force="--force" in sys.argv))
