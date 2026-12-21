"""Demo data for the defence.

Two seeded demo organisations with five kiosks between them, plus the
landing-page demo organisation created at the end (a third demo tenant, not
listed in .demo.json). Evertas (parking and library) has two active
locations, three kiosks (two parking, one library) and an owner, a manager
and a viewer. Krantas (cafe) has one active location with two cafe kiosks,
an owner and a manager, and a second location, "Shop, Klaipeda", that is
inactive on purpose: it has no kiosk and no member access, is not billable,
and exists so the cafe pricing story is 1 billable location + 2 kiosks on
the proposed Pro label (EUR 9 base + EUR 6 extra kiosk = EUR 15/month
estimate, not billed). There are also a handful of paid, expired and
refused requests, and security events of several types. The parking
kiosks ask for a vehicle plate and the cafe kiosks for an order number
(FR-32).
The library kiosk asks for nothing extra and uses the plain default background:
printing needs no plate, and no built-in scene shows a library.
Every kiosk screen matches its location, and every seeded payment uses a price
from that kiosk's preset list, so the story on screen and in the console agrees.
The one exception in wording is the declined test payment: its description
starts with "decline" (the simulated gateway's test word), but its amount is
still a parking tariff price.

Every demo account the seed creates carries the seeded-demo exemption
from mandatory TOTP (users.totp_demo_exempt), labelled as a demo
exemption in the interface, so the demo signs in with the password
only. Real organisation accounts are not exempt: they set TOTP up
before the console opens and enter a code at every sign-in.

The operator is a separate account (operator@signum.test), never a
demo owner, with its own password: SEED_OPERATOR_PASSWORD from the
environment, or a random one printed once by the seed and kept in
the local .demo.json. The public demo password cannot open /ops.

    python scripts/seed.py
"""

import asyncio
import json
import os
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
OPERATOR_EMAIL = "operator@signum.test"

# The tariffs. A seeded payment description is exactly a preset label
# and its amount is the preset amount: issue pins the description
# server-side, so anything else would be replaced.
PARKING_PRESETS = [
    {"label": "Parking 30 minutes", "amount_minor": 250, "duration_minutes": 30},
    {"label": "Parking 1 hour", "amount_minor": 500, "duration_minutes": 60},
    {"label": "Parking 2 hours", "amount_minor": 700, "duration_minutes": 120},
]
CAFE_PRESETS = [
    {"label": "Espresso", "amount_minor": 250},
    {"label": "Coffee and cake", "amount_minor": 450},
    {"label": "Lunch menu", "amount_minor": 890},
]
LIBRARY_PRESETS = [
    {"label": "Printing", "amount_minor": 300},
    {"label": "Printing and binding", "amount_minor": 600},
]


async def add_location(session, org_id: str, name: str, address: str | None = None) -> Location:
    location = Location(id=new_id(), organisation_id=org_id, name=name, address=address)
    session.add(location)
    await session.commit()
    return location


async def add_member(session, org_id: str, email: str, role: str, location_ids: list[str]):
    # Seeded demo account: labelled demo exemption from mandatory TOTP.
    user = User(id=new_id(), email=email, password_hash=passwords.hash_password(PASSWORD),
                totp_demo_exempt=True, is_demo=True)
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
                description: str, context_value: str | None = None):
    auth = KioskAuth(kiosk=kiosk, location=location, organisation=organisation)
    return await payments.issue(
        session, auth, amount_minor=amount, currency="EUR", description=description,
        settings=get_settings(), context_value=context_value,
    )


async def scan_and_pay(session, issued, address="203.0.113.10"):
    token = issued.address.split("/pay/", 1)[1]
    payload_b64, signature_b64 = token.rsplit(".", 1)
    outcome = await payments.open_address(
        session, payload_b64=payload_b64, signature_b64=signature_b64, source_address=address,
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
            location_name="Parking, Kaunas", settings=settings, allow_reserved_demo=True,
        )
        owner.totp_demo_exempt = True  # seeded demo exemption, labelled in the UI
        org.is_demo = True
        owner.is_demo = True
        org.plan = "business"  # parking: 2 locations, 3 kiosks
        await session.commit()
        parking = (
            await session.execute(select(Location).where(Location.organisation_id == org.id))
        ).scalars().first()
        library = await add_location(session, org.id, "Library, Vilnius", "Gedimino 1")

        ctx = await access.resolve(session, owner, org.id)
        kiosk1, secret1 = await kiosks.enrol(
            session, ctx, location_id=parking.id, name="Parking kiosk 1"
        )
        kiosk2, secret2 = await kiosks.enrol(
            session, ctx, location_id=parking.id, name="Parking kiosk 2"
        )
        kiosk3, secret3 = await kiosks.enrol(
            session, ctx, location_id=library.id, name="Library kiosk"
        )

        # What the parking screen offers (FR-25): the parking tariff, a cap on
        # a typed amount, and the car-park scene.
        kiosk1.amount_presets = [dict(preset) for preset in PARKING_PRESETS]
        kiosk1.max_amount_minor = 2000
        kiosk1.background_scene = "parking"
        # The parking kiosk asks which car the payment is for (FR-32).
        kiosk1.context_type = "parking_plate"
        kiosk1.context_label = "Vehicle plate"
        await session.commit()

        # The second parking kiosk offers the same tariff and scene, and the
        # library kiosk offers printing with the library scene.
        kiosk2.amount_presets = [dict(preset) for preset in PARKING_PRESETS]
        kiosk2.max_amount_minor = 2000
        kiosk2.background_scene = "parking"
        kiosk2.context_type = "parking_plate"
        kiosk2.context_label = "Vehicle plate"
        # The library kiosk is for printing: price buttons, nothing extra to
        # type, and the library background. Set every field explicitly
        # so it can never inherit a plate prompt or a car-park scene.
        kiosk3.amount_mode = "customer"
        kiosk3.fixed_amount_minor = None
        kiosk3.fixed_label = None
        kiosk3.amount_presets = [dict(preset) for preset in LIBRARY_PRESETS]
        kiosk3.max_amount_minor = 2000
        kiosk3.context_type = "none"
        kiosk3.context_label = None
        kiosk3.background_scene = "library"
        kiosk3.background_image = None
        kiosk3.background_mime = None
        kiosk3.background_updated_at = None
        await session.commit()

        await add_member(session, org.id, "manager@evertas.test", "manager", [parking.id])
        await add_member(session, org.id, "viewer@evertas.test", "viewer", [parking.id, library.id])

        # ---------------------------------------------------------- tenant two
        owner2, org2 = await orgs.register(
            session, org_name="Krantas, UAB", email="owner@krantas.test", password=PASSWORD,
            location_name="Cafe, Kaunas", settings=settings, allow_reserved_demo=True,
        )
        owner2.totp_demo_exempt = True  # seeded demo exemption, labelled in the UI
        # Never the operator: the public demo password must not open /ops.
        owner2.is_operator = False
        org2.is_demo = True
        owner2.is_demo = True
        org2.plan = "pro"  # cafe: 1 billable location + 2 kiosks (see below)
        await session.commit()
        cafe = (
            await session.execute(select(Location).where(Location.organisation_id == org2.id))
        ).scalars().first()
        shop = await add_location(session, org2.id, "Shop, Klaipeda", "Taikos 5")
        # Inactive on purpose: no kiosk, no member access, not billable, so the
        # cafe story stays 1 billable location + 2 kiosks = proposed Pro
        # estimate EUR 15/month ex-VAT (9 base + 6 extra kiosk), not billed.
        shop.status = "inactive"
        await session.commit()
        ctx2 = await access.resolve(session, owner2, org2.id)
        cafe_kiosk, cafe_secret = await kiosks.enrol(
            session, ctx2, location_id=cafe.id, name="Kiosk 1"
        )
        # The cafe kiosk asks for the order number instead (FR-32).
        cafe_kiosk.context_type = "order_number"
        cafe_kiosk.context_label = "Order number"
        cafe_kiosk.background_scene = "cafe"
        # Presets before any payment is issued: issue pins the
        # description to a preset label only if the kiosk has it.
        cafe_kiosk.amount_presets = [dict(preset) for preset in CAFE_PRESETS]
        await session.commit()
        cafe_kiosk2, cafe_secret2 = await kiosks.enrol(session, ctx2, location_id=cafe.id, name="Cafe kiosk 2")
        cafe_kiosk2.context_type = "order_number"
        cafe_kiosk2.context_label = "Order number"
        cafe_kiosk2.background_scene = "cafe"
        cafe_kiosk2.amount_presets = [dict(preset) for preset in CAFE_PRESETS]
        cafe_kiosk2.max_amount_minor = 2000  # same cap as the first cafe kiosk
        # stale kiosk story: library kiosk not seen for 8 days
        kiosk3.last_seen_at = datetime.now(timezone.utc) - timedelta(days=8)
        await session.commit()
        await add_member(session, org2.id, "manager@krantas.test", "manager", [cafe.id])

        # ---------------------------------------------------------- operator
        # Separate from every demo owner, no organisation membership,
        # not a demo account, and not on the public demo password.
        operator_password = os.environ.get("SEED_OPERATOR_PASSWORD") or token(24)
        operator = User(
            id=new_id(), email=OPERATOR_EMAIL,
            password_hash=passwords.hash_password(operator_password),
            is_operator=True, is_demo=False, totp_demo_exempt=False,
        )
        session.add(operator)
        await session.commit()

        # ---------------------------------------------------------- payments
        paid = await issue(
            session, kiosk1, parking, org, 500, "Parking 1 hour",
            context_value="ABC 123",
        )
        await scan_and_pay(session, paid)

        duplicate = await issue(session, kiosk1, parking, org, 500, "Parking 1 hour", context_value="ABC123")
        await scan_and_pay(session, duplicate)
        paid2 = await issue(session, kiosk2, parking, org, 250, "Parking 30 minutes", context_value="DEF 456")
        await scan_and_pay(session, paid2, address="198.51.100.7")

        # Declined test payment at a tariff price (Parking 2 hours): only
        # the description is a test word, never the amount.
        declined = await issue(
            session, kiosk1, parking, org, 700, "decline: card test",
            context_value="XYZ-789",
        )

        # a cafe order, paid by order number
        cafe_paid = await issue(
            session, cafe_kiosk, cafe, org2, 450, "Coffee and cake",
            context_value="0042",
        )
        await scan_and_pay(session, cafe_paid)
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

        target = await issue(
            session, kiosk1, parking, org, 700, "Parking 2 hours",
            context_value="ABC123",
        )
        token_part = target.address.split("/pay/", 1)[1]
        payload_b64, signature_b64 = token_part.rsplit(".", 1)
        changed = payload_mod.b64d(payload_b64).replace(b"|700|", b"|100|")
        await payments.open_address(
            session, payload_b64=payload_mod.b64e(changed), signature_b64=signature_b64,
            source_address="203.0.113.44", settings=settings,
        )

        # A repeated scan of an already-paid code. The same car came back
        # and paid for a longer stay (1 hour, not the earlier 30 minutes),
        # so the two DEF 456 payments today are not identical rows.
        repeat = await issue(session, kiosk2, parking, org, 500, "Parking 1 hour", context_value="DEF 456")
        await scan_and_pay(session, repeat)
        token_part = repeat.address.split("/pay/", 1)[1]
        payload_b64, signature_b64 = token_part.rsplit(".", 1)
        await payments.open_address(
            session, payload_b64=payload_b64, signature_b64=signature_b64,
            source_address="203.0.113.44", settings=settings,
        )

        # Today at the cafe: the cafe screen (menu presets, coffee-counter
        # scene) and two paid orders at menu prices, so the second tenant is
        # not empty when the operator console is opened.
        cafe_kiosk.name = "Cafe kiosk"
        cafe_kiosk.amount_presets = [dict(preset) for preset in CAFE_PRESETS]
        cafe_kiosk.max_amount_minor = 2000
        cafe_kiosk.background_scene = "cafe"
        await session.commit()
        cafe_order = await issue(session, cafe_kiosk, cafe, org2, 450, "Coffee and cake", context_value="0043")
        await scan_and_pay(session, cafe_order)
        cafe_order2 = await issue(session, cafe_kiosk, cafe, org2, 250, "Espresso", context_value="0044")
        await scan_and_pay(session, cafe_order2, address="198.51.100.21")

        # 30 days of approved parking payments, so the sparkline is real data
        # and not a single spike on the day the demo was seeded. The first
        # four are earlier today (anchored to local midnight, so a seed run
        # just after midnight still lands today, never yesterday or in the
        # future); the rest spread over the previous 28 days. Amounts cycle
        # through the parking tariff, so history matches the screen prices.
        from app.models import PaymentRequest, Transaction

        today_start = access.today_start()
        for index in range(30):
            if index < 4:
                when = today_start + (now - today_start) * (index + 1) / 5
            else:
                days_ago = 1 + ((index - 4) * 28) // 26
                when = today_start - timedelta(days=days_ago) + timedelta(hours=8 + index % 9)
            preset = PARKING_PRESETS[index % len(PARKING_PRESETS)]
            request_row = PaymentRequest(
                id=new_id(), organisation_id=org.id,
                kiosk_id=(kiosk1 if index % 2 == 0 else kiosk2).id, ref=ref(),
                description=preset["label"],
                amount_minor=preset["amount_minor"],
                currency="EUR", nonce=token(16), signature=b"seed", key_id=org.signing_key_id,
                issued_at=when, expires_at=when + timedelta(seconds=90), status="paid",
                context_type="parking_plate", context_label="Vehicle plate",
                context_value=f"ABC{100 + index}",
                duration_minutes=preset["duration_minutes"],
                grace_minutes_snapshot=10,
                valid_until=when + timedelta(
                    seconds=40, minutes=preset["duration_minutes"]
                ),
                scanned_at=when + timedelta(seconds=30), created_at=when,
            )
            session.add(request_row)
            await session.flush()
            session.add(
                Transaction(
                    id=new_id(), payment_request_id=request_row.id, reference=ref(),
                    status="approved", amount_minor=request_row.amount_minor,
                    created_at=when + timedelta(seconds=40),
                )
            )
        await session.commit()

        # a few more events so the dashboard has something to show
        for kind in (events.KIOSK_AUTH_FAILED, events.RATE_LIMITED, events.UNKNOWN_CODE):
            await events.log(session, type=kind, organisation_id=org.id,
                             kiosk_id_verified=kiosk1.id, source_address="203.0.113.99",
                             secret=settings.session_secret)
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
        "operator": {"email": OPERATOR_EMAIL, "password": operator_password},
        "organisations": [{"id": org.id, "name": org.name, "owner": "owner@evertas.test"},
                          {"id": org2.id, "name": org2.name, "owner": "owner@krantas.test"}],
        "kiosks": [
            {"id": kiosk1.id, "secret": secret1, "organisation": org.name, "location": "Parking, Kaunas"},
            {"id": kiosk2.id, "secret": secret2, "organisation": org.name, "location": "Parking, Kaunas"},
            {"id": kiosk3.id, "secret": secret3, "organisation": org.name, "location": "Library, Vilnius"},
            {"id": cafe_kiosk.id, "secret": cafe_secret, "organisation": org2.name, "location": "Cafe, Kaunas"},
            {"id": cafe_kiosk2.id, "secret": cafe_secret2, "organisation": org2.name, "location": "Cafe, Kaunas"},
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
    print(f"  {OPERATOR_EMAIL} / {operator_password}   (operator, /ops only)")
    print(f"  kiosk 1: {kiosk1.id}  secret {secret1}")
    print(f"  kiosk 2: {kiosk2.id}  secret {secret2}")
    print(f"  kiosk 3: {kiosk3.id}  secret {secret3}")
    print(f"  cafe kiosk: {cafe_kiosk.id}  secret {cafe_secret}")
    print(f"  cafe kiosk 2: {cafe_kiosk2.id}  secret {cafe_secret2}")


if __name__ == "__main__":
    import sys

    asyncio.run(main(force="--force" in sys.argv))
