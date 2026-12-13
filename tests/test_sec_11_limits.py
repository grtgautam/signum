"""SEC-11: the kiosk code endpoint is rate limited."""

from conftest import enrol_kiosk, first_location, make_org, signin


async def test_sec_11_thirteen_codes_in_a_minute_is_refused(client):
    await make_org()
    await signin(client)
    kiosk_id, secret = await enrol_kiosk(client, await first_location(client))
    headers = {"Authorization": f"Kiosk {kiosk_id}:{secret}"}

    statuses = []
    for _ in range(13):
        response = await client.post(
            "/kiosk/api/codes", json={"amount_minor": 500, "currency": "EUR"}, headers=headers
        )
        statuses.append(response.status_code)

    assert statuses[:12] == [200] * 12
    assert statuses[12] == 429
