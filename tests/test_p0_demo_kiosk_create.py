"""P0-1 regression: a demo owner can create kiosks at every location and
with every context option, and the secret is shown once on success."""

import re

from sqlalchemy import func, select

from conftest import csrf, make_org, signin

from app.db import SessionLocal
from app.ids import new_id
from app.models import Kiosk, Location, Organisation, User


async def test_p0_1_demo_kiosk_create_matrix_both_locations_all_contexts(client):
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
            assert response.status_code == 200, response.text[:500]
            html = response.text
            assert 'id="kiosk-secret-card"' in html
            assert "This sign-in code is shown once" in html
            assert "no card" not in html.lower()
            assert await _kiosk_count(location_id) == before + 1
            match = re.search(
                r"<dt>Sign-in code</dt><dd><code>([^<]+)</code></dd>", html
            )
            assert match, "secret was not shown on creation"
            secret = match.group(1)

            async with SessionLocal() as session:
                kiosk = (
                    await session.execute(
                        select(Kiosk).where(
                            Kiosk.location_id == location_id,
                            Kiosk.name == name,
                        )
                    )
                ).scalars().one()
                assert kiosk.secret_hash and secret.encode() not in kiosk.secret_hash
                kiosk_id = kiosk.id

            later = await client.get(f"/app/kiosks/{kiosk_id}")
            assert later.status_code == 200
            assert secret not in later.text, "secret must not be shown again"
            assert secret not in (
                await client.get(f"/app/locations/{location_id}/kiosks/new")
            ).text


async def _kiosk_count(location_id: str) -> int:
    async with SessionLocal() as session:
        return (
            await session.execute(
                select(func.count()).select_from(Kiosk).where(
                    Kiosk.location_id == location_id
                )
            )
        ).scalar_one()
