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
    assert "This email is already registered. Sign in instead." in response.text


async def test_fr_14_short_password_is_refused(client):
    response = await register(
        client, org_name="Third, UAB", email="third@example.test",
        password="short", location_name="Somewhere",
    )
    assert response.status_code == 400
    assert "at least 12" in response.text


async def test_register_wizard_parking_kiosk_logo_and_totp(client, db):
    """Wizard: account, org type + logo, location, first kiosk, review.

    Creation is atomic and mandatory TOTP setup still comes before
    the dashboard; the kiosk secret is shown once before setup.
    """
    import io
    import re

    from PIL import Image

    from app.models import Kiosk, Location, Organisation
    from conftest import complete_totp, csrf

    buffer = io.BytesIO()
    Image.new("RGBA", (120, 80), (20, 120, 90, 255)).save(buffer, format="PNG")
    page = await client.get("/register")
    assert "Step by step" in page.text
    assert "Organisation type" in page.text
    response = await client.post(
        "/register",
        data={
            "csrf": csrf(page.text), "agree_terms": "1",
            "email": "wizard@example.test",
            "password": PASSWORD, "org_name": "Wizard Parking, UAB",
            "business_type": "parking", "location_name": "Parking, Kaunas",
            "location_address": "Savanoriu 1", "create_kiosk": "1",
            "kiosk_name": "Parking kiosk 1", "context_type": "parking_plate",
            "context_label": "Vehicle plate", "max_amount": "20.00",
            "preset_label": ["Parking 1 hour", "Parking 2 hours", ""],
            "preset_amount": ["5.00", "7.00", ""],
        },
        files={"logo": ("logo.png", buffer.getvalue(), "image/png")},
        follow_redirects=False,
    )
    assert response.status_code == 200, response.text
    assert "Save your kiosk sign-in code" in response.text
    assert "no-store" in response.headers.get("cache-control", "")
    kiosk_id = re.search(r"Kiosk id<br><code>([A-Z0-9]{12})</code>", response.text).group(1)
    secret = re.search(r"Kiosk sign-in code<br><code>(ksk_[^<]+)</code>", response.text).group(1)
    # No dashboard before mandatory TOTP setup is finished.
    assert (await client.get("/app", follow_redirects=False)).status_code == 303

    org = (await db.execute(select(Organisation))).scalar_one()
    assert org.logo_image and org.logo_mime == "image/webp"
    location = (await db.execute(select(Location))).scalar_one()
    assert location.address == "Savanoriu 1"
    kiosk = (await db.execute(select(Kiosk))).scalar_one()
    assert kiosk.id == kiosk_id
    assert kiosk.context_type == "parking_plate"
    assert kiosk.background_scene == "parking"
    assert kiosk.amount_presets == [
        {"label": "Parking 1 hour", "amount_minor": 500},
        {"label": "Parking 2 hours", "amount_minor": 700},
    ]
    assert secret.encode() not in (kiosk.secret_hash or b"")

    done = await complete_totp(client, response, "wizard@example.test")
    assert done.headers["location"] == "/app"
    assert (await client.get("/app")).status_code == 200
    me = await client.get(
        "/kiosk/api/me", headers={"Authorization": f"Kiosk {kiosk_id}:{secret}"}
    )
    assert me.status_code == 200, me.text


async def test_register_wizard_skip_kiosk_and_bad_preset_creates_nothing(client, db):
    from app.models import Kiosk, Organisation, User
    from conftest import csrf, register

    # A bad preset is refused before anything is created.
    page = await client.get("/register")
    bad = await client.post(
        "/register",
        data={
            "csrf": csrf(page.text), "agree_terms": "1",
            "email": "badpreset@example.test",
            "password": PASSWORD, "org_name": "Bad, UAB",
            "business_type": "cafe", "location_name": "Cafe",
            "create_kiosk": "1", "kiosk_name": "Cafe kiosk 1",
            "context_type": "order_number", "context_label": "Order number",
            "preset_label": ["Espresso"], "preset_amount": ["not-a-price"],
        },
        follow_redirects=False,
    )
    assert bad.status_code == 400
    assert (await db.execute(select(User))).scalars().all() == []
    assert (await db.execute(select(Organisation))).scalars().all() == []

    # An oversized logo is refused and creates nothing.
    from app.services import screen

    page = await client.get("/register")
    big = await client.post(
        "/register",
        data={
            "csrf": csrf(page.text), "agree_terms": "1",
            "email": "biglogo@example.test",
            "password": PASSWORD, "org_name": "Big, UAB",
            "business_type": "cafe", "location_name": "Cafe",
        },
        files={"logo": ("logo.png", b"x" * (screen.MAX_LOGO_BYTES + 1), "image/png")},
        follow_redirects=False,
    )
    assert big.status_code == 400
    assert (await db.execute(select(User))).scalars().all() == []
    assert (await db.execute(select(Organisation))).scalars().all() == []

    # Skipping the kiosk still registers and forces TOTP setup.
    response = await register(
        client, org_name="Skip, UAB", email="skip@example.test",
        password=PASSWORD, location_name="Shop", business_type="shop",
    )
    assert response.headers["location"] == "/app"
    assert (await client.get("/app")).status_code == 200
    assert (await db.execute(select(Kiosk))).scalars().all() == []
