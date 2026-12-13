"""FR-14 and NFR-04: one form creates the organisation, the owner, the key and the first location."""

from sqlalchemy import func, select

from conftest import PASSWORD, make_org, register


async def test_fr_14_registration_creates_everything(client, db):
    from app.models import Kiosk, Location, Membership, Organisation, SigningKey, User

    response = await register(
        client, org_name="Krantas, UAB", email="owner@krantas.test",
        password=PASSWORD, location_name="Library, Vilnius",
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/app"

    assert (await db.execute(select(func.count()).select_from(User))).scalar_one() == 1
    assert (await db.execute(select(func.count()).select_from(Organisation))).scalar_one() == 1
    assert (await db.execute(select(func.count()).select_from(Membership))).scalar_one() == 1
    assert (await db.execute(select(func.count()).select_from(Location))).scalar_one() == 1
    assert (await db.execute(select(func.count()).select_from(SigningKey))).scalar_one() == 1
    assert (await db.execute(select(func.count()).select_from(Kiosk))).scalar_one() == 0

    org = (await db.execute(select(Organisation))).scalar_one()
    assert org.signing_key_id is not None

    dashboard = await client.get("/app")
    assert dashboard.status_code == 200
    assert "Krantas, UAB" in dashboard.text


async def test_fr_14_duplicate_email_is_refused(client):
    await make_org(email="same@example.test")
    response = await register(
        client, org_name="Second, UAB", email="same@example.test",
        password=PASSWORD, location_name="Somewhere",
    )
    assert response.status_code == 400
    assert "already exists" in response.text


async def test_fr_14_short_password_is_refused(client):
    response = await register(
        client, org_name="Third, UAB", email="third@example.test",
        password="short", location_name="Somewhere",
    )
    assert response.status_code == 400
    assert "at least 12" in response.text
