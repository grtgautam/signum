"""The customer address is /pay/..., and a refusal offers no payment route.

The pay page words the two checks honestly: the server verified the signature
before the page opened and decides; the browser check is advisory. There is
one pay button, and the receipt says the payment was simulated.
"""

import io
from pathlib import Path

from PIL import Image

from conftest import csrf, enrol_kiosk, first_location, issue_code, make_org, signin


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
    assert "Pay 5.00 EUR (simulated)" in form.text
    assert "pay-check" in form.text
    assert "Server verified this code" in form.text
    assert "Browser check (advisory)" in form.text
    assert "advisory only" in form.text
    assert "Paying for" in form.text
    assert "Parking, 1 hour" in form.text
    assert "Evertas, UAB" in form.text
    # One pay button: no second wallet form posting to the same endpoint.
    assert form.text.count('id="paybutton"') == 1
    assert "walletbutton" not in form.text
    assert form.text.count('action="/pay/session/pay"') == 1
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


async def test_pay_form_shows_the_organisation_logo_when_one_is_set(client):
    info = await make_org()
    await signin(client)
    buffer = io.BytesIO()
    Image.new("RGBA", (160, 90), (20, 120, 90, 255)).save(buffer, format="PNG")
    page = await client.get("/app/settings")
    uploaded = await client.post(
        "/app/settings/logo",
        data={"csrf": csrf(page.text)},
        files={"logo": ("logo.png", buffer.getvalue(), "image/png")},
    )
    assert uploaded.status_code == 303, uploaded.text

    kiosk_id, secret = await enrol_kiosk(client, await first_location(client))
    data = await issue_code(client, kiosk_id, secret)
    await client.get(data["address"], follow_redirects=False)
    form = await client.get("/pay/session")
    assert f'src="/org/{info["org_id"]}/logo"' in form.text
    assert "payee-logo" in form.text


async def test_receipt_says_simulated_and_prints_clean(client):
    await make_org()
    await signin(client)
    kiosk_id, secret = await enrol_kiosk(client, await first_location(client))
    data = await issue_code(client, kiosk_id, secret)
    await client.get(data["address"], follow_redirects=False)
    await client.get("/pay/session")
    paid = await client.post("/pay/session/pay", follow_redirects=False)
    assert paid.status_code == 303, paid.text

    receipt = await client.get(paid.headers["location"])
    assert receipt.status_code == 200
    assert "Payment received" in receipt.text
    assert "5.00 EUR" in receipt.text
    assert "Paying for" in receipt.text
    assert "Parking, 1 hour" in receipt.text
    assert "Server verified the signed code" in receipt.text
    assert "Simulated payment — no money moves." in receipt.text
    assert "checked on the device" not in receipt.text

    css = Path("app/static/app.css").read_text(encoding="utf-8")
    print_block = css.split("@media print", 1)[1].split("/* ===", 1)[0]
    for hidden in (".lp-header", ".lp-footer", ".demo-banner", ".receipt .btn"):
        assert hidden in print_block
