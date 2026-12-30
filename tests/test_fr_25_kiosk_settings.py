"""FR-25: the screen picture, the amount mode and who may change them.

Covers the upload rules (type, size, downscale, replace, remove), the two amount
modes with their limits, a preset reaching the payment request, the role checks
and the audit row.
"""

import io
import re

from PIL import Image
from sqlalchemy import select

from conftest import BASE, csrf, first_location, make_org, signin

PASSWORD = "Correct-Horse-Battery-9!"


# ------------------------------------------------------------------ helpers
def picture(size=(400, 300), fmt="PNG", colour=(20, 120, 90)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, colour).save(buffer, format=fmt)
    return buffer.getvalue()


async def enrol(client, location_id, name="Kiosk 2", **fields):
    token = csrf((await client.get("/app/locations")).text)
    data = {"name": name, "csrf": token}
    data.update(fields)
    response = await client.post(f"/app/locations/{location_id}/kiosks/new", data=data)
    assert response.status_code == 200, response.text
    kiosk_id = re.search(r"<code>([A-Z0-9]{12})</code>", response.text).group(1)
    secret = re.search(r"<code>(ksk_[^<]+)</code>", response.text).group(1)
    return kiosk_id, secret, response


async def save_settings(client, kiosk_id, **fields):
    token = csrf((await client.get(f"/app/kiosks/{kiosk_id}")).text)
    files = None
    if "background" in fields:
        name, raw, mime = fields.pop("background")
        files = {"background": (name, raw, mime)}
    data = {"csrf": token}
    data.update(fields)
    return await client.post(f"/app/kiosks/{kiosk_id}/settings", data=data, files=files)


async def add_member(db, org_id, email, role, location_ids):
    from app.ids import new_id
    from app.models import Membership, MembershipLocation, User
    from app.security import passwords

    user = User(id=new_id(), email=email, password_hash=passwords.hash_password(PASSWORD))
    db.add(user)
    await db.flush()
    membership = Membership(id=new_id(), organisation_id=org_id, user_id=user.id, role=role)
    db.add(membership)
    await db.flush()
    for location_id in location_ids:
        db.add(MembershipLocation(membership_id=membership.id, location_id=location_id))
    await db.commit()
    return user


async def issue(client, kiosk_id, secret, amount_minor, description=None):
    return await client.post(
        "/kiosk/api/codes",
        json={"amount_minor": amount_minor, "currency": "EUR", "description": description},
        headers={"Authorization": f"Kiosk {kiosk_id}:{secret}"},
    )


# ------------------------------------------------------------------ picture
async def test_fr_25_image_upload_is_accepted_and_served(client):
    await make_org()
    await signin(client)
    kiosk_id, _, _ = await enrol(client, await first_location(client))

    response = await save_settings(
        client, kiosk_id, background=("scene.png", picture(), "image/png")
    )
    assert response.status_code == 303, response.text

    served = await client.get(f"/kiosk/{kiosk_id}/background")
    assert served.status_code == 200
    assert served.headers["content-type"] == "image/webp"
    assert "max-age" in served.headers["cache-control"]
    assert served.headers["etag"]

    again = await client.get(
        f"/kiosk/{kiosk_id}/background", headers={"If-None-Match": served.headers["etag"]}
    )
    assert again.status_code == 304


async def test_fr_25_image_of_the_wrong_type_is_refused(client):
    await make_org()
    await signin(client)
    kiosk_id, _, _ = await enrol(client, await first_location(client))

    response = await save_settings(
        client, kiosk_id, background=("notes.txt", b"this is not a picture", "text/plain")
    )
    assert response.status_code == 400
    assert "JPEG, PNG or WebP" in response.text
    assert (await client.get(f"/kiosk/{kiosk_id}/background")).status_code == 404


async def test_fr_25_empty_and_wrong_extension_background_are_refused(client):
    await make_org()
    await signin(client)
    kiosk_id, _, _ = await enrol(client, await first_location(client))

    empty = await save_settings(
        client, kiosk_id, background=("empty.png", b"", "image/png")
    )
    assert empty.status_code == 400
    assert "Choose an image file" in empty.text

    wrong_name = await save_settings(
        client, kiosk_id, background=("scene.txt", picture(), "text/plain")
    )
    assert wrong_name.status_code == 400
    assert "JPEG, PNG or WebP" in wrong_name.text
    assert (await client.get(f"/kiosk/{kiosk_id}/background")).status_code == 404

    token = csrf((await client.get("/app/locations")).text)
    location_id = await first_location(client)
    response = await client.post(
        f"/app/locations/{location_id}/kiosks/new",
        data={"name": "Empty picture", "csrf": token, "amount_mode": "customer"},
        files={"background": ("empty.png", b"", "image/png")},
    )
    assert response.status_code == 400
    assert "Choose an image file" in response.text


async def test_fr_25_image_above_five_megabytes_is_refused(client):
    await make_org()
    await signin(client)
    kiosk_id, _, _ = await enrol(client, await first_location(client))

    big = picture(size=(1200, 1200), fmt="PNG") + b"\0" * (5 * 1024 * 1024)
    response = await save_settings(client, kiosk_id, background=("big.png", big, "image/png"))
    assert response.status_code == 400
    assert "5 MB" in response.text


async def test_fr_25_image_is_downscaled(client, db):
    from app.models import Kiosk

    await make_org()
    await signin(client)
    kiosk_id, _, _ = await enrol(client, await first_location(client))

    large = picture(size=(3000, 2000), fmt="JPEG")
    response = await save_settings(client, kiosk_id, background=("large.jpg", large, "image/jpeg"))
    assert response.status_code == 303, response.text

    stored = await db.get(Kiosk, kiosk_id)
    assert stored.background_image is not None
    stored_fmt = Image.open(io.BytesIO(stored.background_image))
    assert stored_fmt.format == "WEBP"
    assert stored_fmt.width <= 1600 and stored_fmt.height <= 900
    assert stored.background_mime == "image/webp"


async def test_fr_25_image_can_be_replaced_and_removed(client, db):
    from app.models import Kiosk

    await make_org()
    await signin(client)
    kiosk_id, _, _ = await enrol(client, await first_location(client))

    await save_settings(client, kiosk_id, background=("one.png", picture(colour=(1, 2, 3)), "image/png"))
    first = (await db.get(Kiosk, kiosk_id)).background_image

    await save_settings(client, kiosk_id, background=("two.png", picture(colour=(200, 10, 10)), "image/png"))
    second = (await db.get(Kiosk, kiosk_id)).background_image
    assert first != second

    token = csrf((await client.get(f"/app/kiosks/{kiosk_id}")).text)
    response = await client.post(
        f"/app/kiosks/{kiosk_id}/background/remove", data={"csrf": token}
    )
    assert response.status_code == 303
    assert (await client.get(f"/kiosk/{kiosk_id}/background")).status_code == 404


# ------------------------------------------------------------------ amounts
async def test_fr_25_fixed_mode_refuses_any_other_amount(client):
    await make_org()
    await signin(client)
    kiosk_id, secret, _ = await enrol(
        client, await first_location(client),
        amount_mode="fixed", fixed_amount="3.50", fixed_label="Wash and dry",
    )

    wrong = await issue(client, kiosk_id, secret, 500)
    assert wrong.status_code == 409
    assert "fixed amount" in wrong.json()["error"]

    right = await issue(client, kiosk_id, secret, 350)
    assert right.status_code == 200
    assert right.json()["amount_minor"] == 350
    assert right.json()["description"] == "Wash and dry"


async def test_fr_25_customer_mode_refuses_zero_and_above_the_maximum(client):
    await make_org()
    await signin(client)
    kiosk_id, secret, _ = await enrol(
        client, await first_location(client), amount_mode="customer", max_amount="20.00",
    )

    zero = await issue(client, kiosk_id, secret, 0)
    assert zero.status_code == 422

    too_much = await issue(client, kiosk_id, secret, 2001)
    assert too_much.status_code == 409
    assert "maximum" in too_much.json()["error"]

    fine = await issue(client, kiosk_id, secret, 2000, "Coffee")
    assert fine.status_code == 200


async def test_fr_25_a_preset_reaches_the_payment_request(client):
    await make_org()
    await signin(client)
    location_id = await first_location(client)
    kiosk_id, secret, _ = await enrol(
        client, location_id, amount_mode="customer", max_amount="20.00",
        show_presets="1", preset_label_1="Coffee", preset_amount_1="2.50",
        preset_label_2="Parking 1 hour", preset_amount_2="1.20",
    )

    page = await client.get(f"/app/kiosks/{kiosk_id}")
    assert "Coffee" in page.text and "2.50" in page.text

    issued = await issue(client, kiosk_id, secret, 120, "Parking 1 hour")
    assert issued.status_code == 200

    scan = await client.get(issued.json()["address"], follow_redirects=False)
    assert scan.status_code == 303
    form = await client.get("/pay/session")
    assert form.status_code == 200
    assert "Parking 1 hour" in form.text


async def test_fr_25_presets_are_limited_to_six(client):
    await make_org()
    await signin(client)
    token = csrf((await client.get("/app/locations")).text)
    fields = {"name": "Kiosk 2", "csrf": token, "amount_mode": "customer"}
    for index in range(1, 8):
        fields[f"preset_label_{index}"] = f"Item {index}"
        fields[f"preset_amount_{index}"] = "1.00"
    response = await client.post(
        f"/app/locations/{await first_location(client)}/kiosks/new", data=fields
    )
    assert response.status_code == 400
    assert "hold 6 price buttons" in response.text


async def test_fr_25_fixed_mode_needs_an_amount_and_a_label(client):
    await make_org()
    await signin(client)
    token = csrf((await client.get("/app/locations")).text)
    response = await client.post(
        f"/app/locations/{await first_location(client)}/kiosks/new",
        data={"name": "Kiosk 2", "csrf": token, "amount_mode": "fixed"},
    )
    assert response.status_code == 400
    assert "needs an amount" in response.text


# ------------------------------------------------------------------ rights and audit
async def test_fr_25_staff_cannot_change_the_settings(client, db):
    info = await make_org()
    await signin(client)
    kiosk_id, _, _ = await enrol(client, await first_location(client))

    await add_member(db, info["org_id"], "staff@example.test", "viewer", [await first_location(client)])
    await signin(client, email="staff@example.test")

    page = await client.get(f"/app/kiosks/{kiosk_id}")
    assert page.status_code == 200
    assert "Save the settings" not in page.text
    assert "Only an owner or a manager" in page.text

    listing = await client.get("/app/kiosks")
    token = csrf(listing.text)
    response = await client.post(
        f"/app/kiosks/{kiosk_id}/settings",
        data={"csrf": token, "amount_mode": "customer", "max_amount": "99.00"},
    )
    assert response.status_code == 403


async def test_fr_25_manager_can_change_the_settings(client, db):
    info = await make_org()
    await signin(client)
    kiosk_id, _, _ = await enrol(client, await first_location(client))

    await add_member(db, info["org_id"], "manager@example.test", "manager", [await first_location(client)])
    await signin(client, email="manager@example.test")

    response = await save_settings(
        client, kiosk_id, amount_mode="fixed", fixed_amount="4.20", fixed_label="Locker"
    )
    assert response.status_code == 303
    page = await client.get(f"/app/kiosks/{kiosk_id}")
    assert "Locker" in page.text


async def test_fr_25_every_change_is_audited(client, db):
    from app.models import AuditLog

    await make_org()
    await signin(client)
    kiosk_id, _, _ = await enrol(client, await first_location(client))

    await save_settings(
        client, kiosk_id, amount_mode="customer", max_amount="20.00",
        show_presets="1", preset_label_1="Coffee", preset_amount_1="2.50",
        background=("scene.png", picture(), "image/png"),
    )

    rows = [
        row for row in (await db.execute(select(AuditLog).order_by(AuditLog.created_at))).scalars()
    ]
    actions = [row.action for row in rows]
    assert "kiosk.settings_updated" in actions
    assert "kiosk.background_updated" in actions
    update = next(row for row in rows if row.action == "kiosk.settings_updated")
    assert "customer maximum" in (update.target or "")
    assert "price buttons" in (update.target or "")
    assert update.actor_user_id is not None

    page = await client.get("/app/audit")
    assert "Kiosk settings changed" in page.text
    assert "kiosk.settings_updated" not in page.text
