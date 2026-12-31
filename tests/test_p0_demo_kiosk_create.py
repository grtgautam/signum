"""Demo account read-only: a demo owner cannot create kiosks at any location."""

from sqlalchemy import func, select

from conftest import csrf, make_org, signin

from app.db import SessionLocal
from app.ids import new_id
from app.models import Kiosk, Location, Organisation, User


async def test_demo_kiosk_create_is_refused_at_both_locations(client):
    info = await make_org(
        email="demo-p0-1@example.test", location_name="Parking, Kaunas", totp=False,
    )
    async with SessionLocal() as session:
        user = await session.get(User, info["user_id"])
        org = await session.get(Organisation, info["org_id"])
        user.is_demo = True
        user.totp_demo_exempt = True
        org.is_demo = True
        first = (
            await session.execute(
                select(Location).where(Location.organisation_id == org.id)
            )
        ).scalars().first()
        second = Location(
            id=new_id(), organisation_id=org.id, name="Library, Vilnius",
        )
        session.add(second)
        await session.commit()
        locations = [first.id, second.id]

    await signin(client, info["email"])
    contexts = [
        ("none", ""),
        ("parking_plate", ""),
        ("order_number", ""),
        ("table", ""),
        ("custom", "Print job code"),
    ]
    for location_id in locations:
        for context_type, context_label in contexts:
            new_page = await client.get(
                f"/app/locations/{location_id}/kiosks/new"
            )
            assert new_page.status_code == 200
            token = csrf(new_page.text)
            name = f"QA {location_id[-4:]} {context_type}"
            before = await _kiosk_count(location_id)
            response = await client.post(
                f"/app/locations/{location_id}/kiosks/new",
                data={
                    "csrf": token,
                    "name": name,
                    "context_type": context_type,
                    "context_label": context_label,
                    "amount_mode": "customer",
                    "max_amount": "20.00",
                    "background_scene": "",
                },
            )
            assert response.status_code == 403, response.text[:500]
            html = response.text
            assert "Demo account: changes are not allowed." in html
            assert "read-only" in html
            assert 'id="kiosk-secret-card"' not in html
            assert await _kiosk_count(location_id) == before


async def _kiosk_count(location_id: str) -> int:
    async with SessionLocal() as session:
        return (
            await session.execute(
                select(func.count()).select_from(Kiosk).where(
                    Kiosk.location_id == location_id
                )
            )
        ).scalar_one()
