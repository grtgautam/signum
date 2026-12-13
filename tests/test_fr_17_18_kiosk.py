"""FR-17 and FR-18: the secret is shown once; a revoked kiosk cannot issue codes."""

from conftest import csrf, enrol_kiosk, first_location, issue_code, make_org, signin


async def test_fr_17_secret_is_shown_once(client):
    await make_org()
    await signin(client)
    location_id = await first_location(client)
    kiosk_id, secret = await enrol_kiosk(client, location_id)
    assert secret.startswith("ksk_")

    page = await client.get(f"/app/locations/{location_id}/kiosks/new")
    assert secret not in page.text
    assert kiosk_id not in page.text


async def test_fr_18_revoked_kiosk_cannot_issue(client):
    await make_org()
    await signin(client)
    kiosk_id, secret = await enrol_kiosk(client, await first_location(client))

    page = await client.get(f"/app/kiosks/{kiosk_id}")
    await client.post(f"/app/kiosks/{kiosk_id}/revoke", data={"csrf": csrf(page.text)})

    response = await client.post(
        "/kiosk/api/codes", json={"amount_minor": 500, "currency": "EUR"},
        headers={"Authorization": f"Kiosk {kiosk_id}:{secret}"},
    )
    assert response.status_code == 403


async def test_fr_18_revoked_kiosk_stops_old_codes(client):
    await make_org()
    await signin(client)
    kiosk_id, secret = await enrol_kiosk(client, await first_location(client))
    data = await issue_code(client, kiosk_id, secret)

    page = await client.get(f"/app/kiosks/{kiosk_id}")
    await client.post(f"/app/kiosks/{kiosk_id}/revoke", data={"csrf": csrf(page.text)})

    scan = await client.get(data["address"], follow_redirects=False)
    assert scan.headers["X-Refusal-Reason"] == "inactive"
