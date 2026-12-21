"""The seed tells one story: screens, prices and today's data agree.

Parking kiosks show the parking scene and tariff, the cafe kiosk
shows the cafe scene and menu, the library kiosk shows the library scene, and every seeded payment
uses a preset price (the declined test payment's amount too; only its
description is the gateway's test word). History includes fresh payments
from today, and the repeat DEF 456 car paid a different tariff each time.
"""

import importlib.util
import json
from pathlib import Path

from sqlalchemy import func, select

from app import access
from app.db import SessionLocal
from app.models import Kiosk, Location, Organisation, PaymentRequest, Transaction

ROOT = Path(__file__).resolve().parents[1]


def load_seed():
    spec = importlib.util.spec_from_file_location("seed_story", ROOT / "scripts" / "seed.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def test_seed_screens_prices_and_today_agree():
    seed = load_seed()
    demo_json = ROOT / ".demo.json"
    before = demo_json.read_bytes() if demo_json.exists() else None
    try:
        await seed.main(force=True)
        seeded_demo_json = json.loads(demo_json.read_text(encoding="utf-8"))
    finally:
        if before is None:
            demo_json.unlink(missing_ok=True)
        else:
            demo_json.write_bytes(before)

    async with SessionLocal() as session:
        kiosks = {
            row.name: row
            for row in (await session.execute(select(Kiosk))).scalars()
            if row.name in {"Parking kiosk 1", "Parking kiosk 2", "Library kiosk", "Cafe kiosk"}
        }
        assert set(kiosks) == {
            "Parking kiosk 1", "Parking kiosk 2", "Library kiosk", "Cafe kiosk",
        }
        for name in ("Parking kiosk 1", "Parking kiosk 2"):
            assert kiosks[name].background_scene == "parking"
            assert kiosks[name].amount_presets == seed.PARKING_PRESETS
        assert kiosks["Library kiosk"].background_scene == "library"
        assert kiosks["Library kiosk"].amount_presets == seed.LIBRARY_PRESETS
        assert kiosks["Cafe kiosk"].background_scene == "cafe"
        assert kiosks["Cafe kiosk"].amount_presets == seed.CAFE_PRESETS

        # No screen offers another shop's menu.
        labels = [
            preset["label"]
            for kiosk in kiosks.values()
            for preset in kiosk.amount_presets
        ]
        assert "Wash and dry" not in labels

        orgs = {
            row.name: row
            for row in (await session.execute(select(Organisation))).scalars()
        }
        parking_org = orgs["Evertas, UAB"]
        cafe_org = orgs["Krantas, UAB"]

        # Every paid parking or cafe payment is at a preset price for its label.
        prices = {
            preset["label"]: preset["amount_minor"]
            for preset in seed.PARKING_PRESETS
        }
        prices.update(
            {preset["label"]: preset["amount_minor"] for preset in seed.CAFE_PRESETS}
        )
        paid = (
            await session.execute(
                select(PaymentRequest).where(
                    PaymentRequest.status == "paid",
                    PaymentRequest.organisation_id.in_([parking_org.id, cafe_org.id]),
                )
            )
        ).scalars().all()
        assert paid
        for row in paid:
            assert prices[row.description] == row.amount_minor, row.description

        # Fresh data today for both tenants, counted the way the console does.
        today_start = access.today_start()
        for org in (parking_org, cafe_org):
            count = (
                await session.execute(
                    select(func.count())
                    .select_from(Transaction)
                    .join(
                        PaymentRequest,
                        PaymentRequest.id == Transaction.payment_request_id,
                    )
                    .where(
                        PaymentRequest.organisation_id == org.id,
                        Transaction.status == "approved",
                        Transaction.created_at >= today_start,
                    )
                )
            ).scalar_one()
            assert count >= 2, (org.name, count)

        # The same car (DEF 456) paid twice today, but not identically:
        # 30 minutes first, then a 1-hour return, so no duplicate row.
        def456 = sorted(
            (row.amount_minor, row.description)
            for row in paid
            if row.context_value == "DEF456"
        )
        assert def456 == [
            (250, "Parking 30 minutes"),
            (500, "Parking 1 hour"),
        ], def456

        # The declined test payment is at a parking tariff price; only its
        # description carries the simulated gateway's test word.
        declined = (
            await session.execute(
                select(PaymentRequest).where(
                    PaymentRequest.status == "declined",
                    PaymentRequest.organisation_id == parking_org.id,
                )
            )
        ).scalars().all()
        assert len(declined) == 1
        assert declined[0].description.startswith("decline")
        assert declined[0].amount_minor in {
            preset["amount_minor"] for preset in seed.PARKING_PRESETS
        }

        # Cafe story: two cafe kiosks at the one active cafe location, the
        # second shop location inactive with no kiosk, so the proposed Pro
        # estimate is 1 billable location + 2 kiosks. .demo.json lists all
        # five seeded kiosks, cafe kiosk 2 included.
        cafe_kiosk2 = (
            await session.execute(
                select(Kiosk).where(Kiosk.name == "Cafe kiosk 2")
            )
        ).scalar_one()
        assert cafe_kiosk2.amount_presets == seed.CAFE_PRESETS
        assert cafe_kiosk2.background_scene == "cafe"
        assert cafe_kiosk2.context_type == "order_number"
        assert cafe_kiosk2.max_amount_minor == 2000
        shop = (
            await session.execute(
                select(Location).where(
                    Location.organisation_id == cafe_org.id,
                    Location.name == "Shop, Klaipeda",
                )
            )
        ).scalar_one()
        assert shop.status == "inactive"
        assert cafe_org.plan == "pro"
        demo_kiosk_ids = {entry["id"] for entry in seeded_demo_json["kiosks"]}
        assert len(seeded_demo_json["kiosks"]) == 5
        assert cafe_kiosk2.id in demo_kiosk_ids
        assert {kiosk.id for kiosk in kiosks.values()} <= demo_kiosk_ids

        # The cafe location really holds the cafe kiosk.
        cafe_location = (
            await session.execute(
                select(Location).where(
                    Location.organisation_id == cafe_org.id,
                    Location.name == "Cafe, Kaunas",
                )
            )
        ).scalar_one()
        assert kiosks["Cafe kiosk"].location_id == cafe_location.id
