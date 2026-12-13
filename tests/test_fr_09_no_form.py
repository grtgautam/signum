"""FR-09: the refusal page offers no way to pay."""

from conftest import enrol_kiosk, first_location, issue_code, make_org, signin


async def test_fr_09_refusal_page_has_no_payment_control(client):
    await make_org()
    await signin(client)
    kiosk_id, secret = await enrol_kiosk(client, await first_location(client))
    data = await issue_code(client, kiosk_id, secret)

    await client.get(data["address"], follow_redirects=False)
    refusal = await client.get(data["address"], follow_redirects=False)

    assert refusal.headers["X-Refusal-Reason"] == "used"
    assert 'id="paybutton"' not in refusal.text
    assert "/pay/session" not in refusal.text
    assert "There is no payment control on this page." in refusal.text
    assert "No payment was taken." in refusal.text
