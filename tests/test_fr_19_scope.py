"""FR-19: a manager sees the assigned location and nothing else."""

import re

import httpx

from app.main import app
from conftest import (
    BASE, PASSWORD, accept_invite, csrf, enrol_kiosk, first_location, make_org, signin,
)


async def test_fr_19_manager_is_limited_to_one_location(client, db):
    await make_org()
    await signin(client)
    first = await first_location(client)

    token = csrf((await client.get("/app/locations")).text)
    await client.post("/app/locations", data={"name": "Library, Vilnius", "csrf": token})
    page = await client.get("/app/locations")
    ids = re.findall(r"/app/locations/([A-Z0-9]{12})", page.text)
    second = [i for i in ids if i != first][0]

    await client.post(
        "/app/users/invite",
        data={"email": "manager@example.test", "role": "manager",
              "location_ids": [first], "csrf": token},
    )
    link = re.search(r"/invite/([A-Za-z0-9_-]+)", (await client.get("/app/users")).text)
    if link is None:
        # the link is only rendered once, so invite again and read it from the response
        response = await client.post(
            "/app/users/invite",
            data={"email": "manager2@example.test", "role": "manager",
                  "location_ids": [first], "csrf": token},
        )
        link = re.search(r"/invite/([A-Za-z0-9_-]+)", response.text)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url=BASE) as manager:
        assert (await accept_invite(manager, link.group(1))).status_code == 303
        listing = await manager.get("/app/locations")
        assert "Parking, Kaunas" in listing.text
        assert "Library, Vilnius" not in listing.text

        own = await manager.get(f"/app/locations/{first}")
        assert own.status_code == 200
        foreign = await manager.get(f"/app/locations/{second}")
        assert foreign.status_code == 404

        # a manager may enrol a kiosk at the assigned location only
        allowed = await manager.get(f"/app/locations/{first}/kiosks/new")
        assert allowed.status_code == 200
        denied = await manager.get(f"/app/locations/{second}/kiosks/new")
        assert denied.status_code == 404
