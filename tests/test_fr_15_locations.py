"""FR-15: locations are created, renamed and deactivated, never deleted."""

from conftest import csrf, enrol_kiosk, first_location, issue_code, make_org, signin


async def test_fr_15_location_lifecycle(client):
    await make_org()
    await signin(client)
    page = await client.get("/app/locations")
    token = csrf(page.text)

    created = await client.post(
        "/app/locations", data={"name": "Library, Vilnius", "address": "Gedimino 1", "csrf": token}
    )
    assert created.status_code == 303

    listing = await client.get("/app/locations")
    assert "Library, Vilnius" in listing.text

    location_id = await first_location(client)
    renamed = await client.post(
        f"/app/locations/{location_id}/rename", data={"name": "Parking, Kaunas centre", "csrf": token}
    )
    assert renamed.status_code == 303
    assert "Parking, Kaunas centre" in (await client.get("/app/locations")).text

    deactivated = await client.post(
        f"/app/locations/{location_id}/deactivate", data={"csrf": token}
    )
    assert deactivated.status_code == 303
    listing = await client.get("/app/locations")
    assert "Parking, Kaunas centre" in listing.text  # still listed, not deleted
    assert "inactive" in listing.text


async def test_fr_15_blank_location_name_is_refused(client):
    await make_org()
    await signin(client)
    token = csrf((await client.get("/app/locations")).text)

    created = await client.post(
        "/app/locations", data={"name": "   ", "csrf": token}
    )
    assert created.status_code == 400
    assert "must be 1 to 120 characters" in created.text
    assert "Parking, Kaunas" in (await client.get("/app/locations")).text

    location_id = await first_location(client)
    renamed = await client.post(
        f"/app/locations/{location_id}/rename", data={"name": "  ", "csrf": token}
    )
    assert renamed.status_code == 400
    assert "must be 1 to 120 characters" in renamed.text
    page = await client.get(f"/app/locations/{location_id}")
    assert "Parking, Kaunas" in page.text


async def test_fr_15_inactive_location_stops_its_kiosks(client):
    await make_org()
    await signin(client)
    location_id = await first_location(client)
    kiosk_id, secret = await enrol_kiosk(client, location_id)

    token = csrf((await client.get("/app/locations")).text)
    await client.post(f"/app/locations/{location_id}/deactivate", data={"csrf": token})

    response = await client.post(
        "/kiosk/api/codes", json={"amount_minor": 500, "currency": "EUR"},
        headers={"Authorization": f"Kiosk {kiosk_id}:{secret}"},
    )
    assert response.status_code == 409
    assert "inactive" in response.json()["error"]
