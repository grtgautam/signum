"""The customer address is /pay/..., and a refusal offers no payment route."""

from conftest import enrol_kiosk, first_location, issue_code, make_org, signin


async def test_pay_path_opens_the_form_with_a_local_verifier(client):
    await make_org()
    await signin(client)
    kiosk_id, secret = await enrol_kiosk(client, await first_location(client))
    data = await issue_code(client, kiosk_id, secret)

    opened = await client.get(data["address"], follow_redirects=False)
    assert opened.status_code == 303
    assert opened.headers["location"].startswith("/pay/session#u=")

    form = await client.get("/pay/session")
    assert form.status_code == 200
    assert "Pay 5.00 EUR" in form.text
    assert "pay-check" in form.text
    assert "Verify this code" in form.text
    assert "/static/pay_verify.js" in form.text


async def test_old_p_path_still_opens(client):
    await make_org()
    await signin(client)
    kiosk_id, secret = await enrol_kiosk(client, await first_location(client))
    data = await issue_code(client, kiosk_id, secret)
    legacy = data["address"].replace("/pay/", "/p/")

    opened = await client.get(legacy, follow_redirects=False)
    assert opened.status_code == 303


async def test_refusal_has_no_payment_control(client):
    await make_org()
    response = await client.get("/pay/dGVzdA.AAAA")
    assert response.status_code == 200
    assert response.headers["X-Refusal-Reason"] == "bad-signature"
    assert "This code is not genuine." in response.text
    assert "<form" not in response.text
    assert "Pay " not in response.text.split("This code is not genuine.")[0]
