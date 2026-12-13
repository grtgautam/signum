"""FR-01: an authenticated kiosk requests a code; organisation and location come from the kiosk row."""

from conftest import enrol_kiosk, first_location, issue_code, kiosk_headers, make_org, signin


async def test_fr_01_kiosk_issues_a_code(client):
    await make_org()
    await signin(client)
    location_id = await first_location(client)
    kiosk_id, secret = await enrol_kiosk(client, location_id)

    data = await issue_code(client, kiosk_id, secret)

    assert data["ref"].count("-") == 1
    assert data["address"].startswith("http://localhost:8000/pay/")
    assert data["amount_minor"] == 500


async def test_fr_01_wrong_secret_is_refused(client):
    await make_org()
    await signin(client)
    kiosk_id, _secret = await enrol_kiosk(client, await first_location(client))

    response = await client.post(
        "/kiosk/api/codes", json={"amount_minor": 500, "currency": "EUR"},
        headers=kiosk_headers(kiosk_id, "ksk_wrong"),
    )
    assert response.status_code == 401


async def test_fr_01_unknown_kiosk_gets_the_same_answer(client):
    response = await client.post(
        "/kiosk/api/codes", json={"amount_minor": 500, "currency": "EUR"},
        headers=kiosk_headers("AAAAAAAAAAAA", "ksk_wrong"),
    )
    assert response.status_code == 401
    assert response.json()["error"] == "Not authenticated."


async def test_fr_01_amount_is_validated(client):
    await make_org()
    await signin(client)
    kiosk_id, secret = await enrol_kiosk(client, await first_location(client))

    response = await client.post(
        "/kiosk/api/codes", json={"amount_minor": 0, "currency": "EUR"},
        headers=kiosk_headers(kiosk_id, secret),
    )
    assert response.status_code == 422
