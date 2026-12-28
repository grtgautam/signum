"""Account edits: your own password, the shop name and a location address.

The password form asks for the current password, so a session alone is not
enough. The two shop forms follow the rule of registration: trim, reject an
empty or over-long value, and change nothing when the input is refused.
"""

from sqlalchemy import select

from conftest import PASSWORD, csrf, first_location, make_org, signin, signin_attempt, signout

from app.models import User

NEW_PASSWORD = "A much longer passphrase 2026!"
OLD_USER = "owner@example.test"


def password_token(page: str) -> str:
    return csrf(page)


async def test_account_wrong_current_password_changes_nothing(client):
    await make_org(email=OLD_USER)
    await signin(client, OLD_USER)
    token = password_token((await client.get("/app/me/password")).text)

    response = await client.post(
        "/app/me/password",
        data={"current": "not the right one", "new": NEW_PASSWORD,
              "again": NEW_PASSWORD, "csrf": token},
    )
    assert response.status_code == 400
    assert "current password is not correct" in response.text

    # the old password still signs in, and the new one still does not
    await signout(client)
    assert (await signin_attempt(client, OLD_USER, PASSWORD)).status_code == 303
    await signout(client)
    assert (await signin_attempt(client, OLD_USER, NEW_PASSWORD)).status_code == 400


async def test_account_new_password_replaces_the_hash(client, db):
    org = await make_org(email=OLD_USER)
    before = (await db.get(User, org["user_id"])).password_hash
    await signin(client, OLD_USER)
    token = password_token((await client.get("/app/me/password")).text)

    response = await client.post(
        "/app/me/password",
        data={"current": PASSWORD, "new": NEW_PASSWORD, "again": NEW_PASSWORD, "csrf": token},
    )
    assert response.status_code == 200
    assert "Your password has been changed" in response.text

    db.expire_all()
    after = (await db.get(User, org["user_id"])).password_hash
    assert after != before
    assert after.startswith("$argon2id$")

    await signout(client)
    assert (await signin_attempt(client, OLD_USER, PASSWORD)).status_code == 400
    assert (await signin_attempt(client, OLD_USER, NEW_PASSWORD)).status_code == 303


async def test_account_password_form_needs_its_token(client):
    await make_org(email=OLD_USER)
    await signin(client, OLD_USER)

    response = await client.post(
        "/app/me/password",
        data={"current": PASSWORD, "new": NEW_PASSWORD, "again": NEW_PASSWORD},
    )
    assert response.status_code == 400
    assert "expired" in response.text


async def test_account_password_form_is_closed_to_a_signed_out_visitor(client):
    page = await client.get("/app/me/password", follow_redirects=False)
    assert page.status_code == 303
    assert page.headers["location"].startswith("/signin")

    response = await client.post(
        "/app/me/password",
        data={"current": PASSWORD, "new": NEW_PASSWORD, "again": NEW_PASSWORD, "csrf": "x"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"].startswith("/signin")


async def test_shop_rename_trims_the_name(client):
    await make_org()
    await signin(client)
    token = csrf((await client.get("/app/settings")).text)

    response = await client.post(
        "/app/settings/name", data={"name": "  Krantas, UAB  ", "csrf": token}
    )
    assert response.status_code == 303
    page = await client.get("/app/settings")
    assert "<dt>Name</dt><dd>Krantas, UAB</dd>" in page.text


async def test_shop_rename_rejects_an_empty_name(client):
    await make_org()
    await signin(client)
    token = csrf((await client.get("/app/settings")).text)

    response = await client.post("/app/settings/name", data={"name": "   ", "csrf": token})
    assert response.status_code == 400
    assert "must be 2 to 120 characters" in response.text
    assert "<dt>Name</dt><dd>Evertas, UAB</dd>" in response.text


async def test_location_address_is_edited(client):
    await make_org()
    await signin(client)
    location_id = await first_location(client)
    token = csrf((await client.get(f"/app/locations/{location_id}")).text)

    response = await client.post(
        f"/app/locations/{location_id}/address",
        data={"address": "Gedimino 1, Vilnius", "csrf": token},
    )
    assert response.status_code == 303
    page = await client.get(f"/app/locations/{location_id}")
    assert "Gedimino 1, Vilnius" in page.text


async def test_location_address_rejects_a_value_over_245_bytes(client):
    await make_org()
    await signin(client)
    location_id = await first_location(client)
    token = csrf((await client.get(f"/app/locations/{location_id}")).text)

    response = await client.post(
        f"/app/locations/{location_id}/address", data={"address": "A" * 300, "csrf": token}
    )
    assert response.status_code == 400
    assert "245 bytes" in response.text

    # the stored address did not change
    page = await client.get(f"/app/locations/{location_id}")
    assert "A" * 300 not in page.text
    assert "No address" in page.text
