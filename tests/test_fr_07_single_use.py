"""FR-07: the second scan of a genuine code is refused with the reason used.

The scan is refused on a second device (FR-26 lets the first device reopen its
own code), so the second scan comes from another browser.
"""

import httpx

from conftest import BASE, enrol_kiosk, first_location, issue_code, make_org, signin

from app.main import app


async def test_fr_07_second_scan_is_refused(client):
    await make_org()
    await signin(client)
    kiosk_id, secret = await enrol_kiosk(client, await first_location(client))
    data = await issue_code(client, kiosk_id, secret)

    first = await client.get(data["address"], follow_redirects=False)
    assert first.status_code == 303
    assert first.headers["location"].startswith("/pay/session")

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as other:
        second = await other.get(data["address"], follow_redirects=False)
    assert second.status_code == 200
    assert second.headers["X-Refusal-Reason"] == "used"
    assert "This code has already been used." in second.text
