"""FR-07: the second scan of a genuine code is refused with the reason used."""

from conftest import enrol_kiosk, first_location, issue_code, make_org, signin


async def test_fr_07_second_scan_is_refused(client):
    await make_org()
    await signin(client)
    kiosk_id, secret = await enrol_kiosk(client, await first_location(client))
    data = await issue_code(client, kiosk_id, secret)

    first = await client.get(data["address"], follow_redirects=False)
    assert first.status_code == 303
    assert first.headers["location"].startswith("/pay/session")

    second = await client.get(data["address"], follow_redirects=False)
    assert second.status_code == 200
    assert second.headers["X-Refusal-Reason"] == "used"
    assert "This code has already been used." in second.text
