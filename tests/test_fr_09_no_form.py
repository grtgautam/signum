"""FR-09: the refusal page offers no way to pay."""

import httpx

from conftest import BASE, enrol_kiosk, first_location, issue_code, make_org, signin

from app.main import app


async def test_fr_09_refusal_page_has_no_payment_control(client):
    await make_org()
    await signin(client)
    kiosk_id, secret = await enrol_kiosk(client, await first_location(client))
    data = await issue_code(client, kiosk_id, secret)

    await client.get(data["address"], follow_redirects=False)
    # the second scan comes from another phone, which is refused (FR-26)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as other:
        refusal = await other.get(data["address"], follow_redirects=False)

    assert refusal.headers["X-Refusal-Reason"] == "used"
    assert 'id="paybutton"' not in refusal.text
    assert "/pay/session" not in refusal.text
    assert "There is no payment control on this page." in refusal.text
    assert "No payment was taken from this phone." in refusal.text
