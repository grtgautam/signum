"""FR-24: a kiosk that issues many codes and is never scanned is marked, and can still be paid."""

from conftest import enrol_kiosk, first_location, issue_code, make_org, signin


async def test_fr_24_marking_rule_and_payment(client):
    await make_org()
    await signin(client)
    kiosk_id, secret = await enrol_kiosk(client, await first_location(client))

    codes = [await issue_code(client, kiosk_id, secret) for _ in range(10)]

    overview = await client.get("/app")
    assert "marked for inspection" in overview.text

    kiosk_page = await client.get(f"/app/kiosks/{kiosk_id}")
    assert "marked for inspection" in kiosk_page.text

    # the mark never blocks a payment
    await client.get(codes[0]["address"], follow_redirects=False)
    paid = await client.post("/pay/session/pay", follow_redirects=False)
    assert paid.status_code == 303
    assert "Payment complete" in (await client.get(paid.headers["location"])).text
