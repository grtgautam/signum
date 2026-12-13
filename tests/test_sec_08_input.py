"""SEC-08: every POST body is validated, and unknown fields are refused."""

from conftest import enrol_kiosk, first_location, make_org, signin


async def test_sec_08_extra_fields_are_refused(client):
    await make_org()
    await signin(client)
    kiosk_id, secret = await enrol_kiosk(client, await first_location(client))

    response = await client.post(
        "/kiosk/api/codes",
        json={"amount_minor": 500, "currency": "EUR", "organisation_id": "AAAAAAAAAAAA"},
        headers={"Authorization": f"Kiosk {kiosk_id}:{secret}"},
    )
    assert response.status_code == 422


async def test_sec_08_limits_are_enforced(client):
    await make_org()
    await signin(client)
    kiosk_id, secret = await enrol_kiosk(client, await first_location(client))
    headers = {"Authorization": f"Kiosk {kiosk_id}:{secret}"}

    too_long = await client.post(
        "/kiosk/api/codes",
        json={"amount_minor": 500, "currency": "EUR", "description": "x" * 81},
        headers=headers,
    )
    assert too_long.status_code == 422

    too_big = await client.post(
        "/kiosk/api/codes",
        json={"amount_minor": 100_000_000, "currency": "EUR"},
        headers=headers,
    )
    assert too_big.status_code == 422

    bad_currency = await client.post(
        "/kiosk/api/codes", json={"amount_minor": 500, "currency": "eur"}, headers=headers
    )
    assert bad_currency.status_code == 422
