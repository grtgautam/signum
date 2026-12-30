"""The landing page is a real interface: it issues and consumes a real code."""

import re

from conftest import make_org


async def test_landing_page_has_the_required_copy(client):
    page = await client.get("/")
    assert page.status_code == 200
    text = page.text
    assert "Signum" in text
    assert "Signet" not in text
    assert "Pay from your phone with a code that changes every time." in text
    assert "Demo system — payments are simulated." in text
    assert "Create organisation account" in text
    assert "Sign in" in text
    assert "Three steps" in text
    assert "How a payment works" in text
    assert "Enter your plate, order or job code" in text
    assert "Scan the fresh QR code" in text
    assert "Check, then pay on your phone" in text
    assert "Parking" in text and "Cafe" in text and "Library" in text
    assert "Staff search the plate or order" in text
    assert "Pricing proposal" in text
    assert "€9.00" in text and "€19.00" in text
    assert "proposal only" in text
    assert "kiosk-amount.png" in text
    assert "kiosk-details.png" in text
    assert "landing-hero.png" in text
    assert "phone-payment.png" in text
    assert "Every code is signed by the organisation, lasts 90 seconds and works once." in text
    assert "Never pay from a photo, printout or sticker of a QR code" in text
    assert "Open an account" not in text
    assert "Gateway answers" not in text
    assert "4:59" not in text
    assert "carousel" not in text.lower()
    assert "See a scan" not in text
    assert "money goes straight" not in text.lower()


async def test_landing_page_has_the_steps_slideshow(client):
    page = await client.get("/")
    assert page.status_code == 200
    text = page.text
    assert "data-slideshow" in text
    assert text.count('data-slide role="group"') == 3
    assert text.count("data-slide-dot=") == 3
    assert "data-slide-prev" in text
    assert "data-slide-next" in text
    assert "data-slide-toggle" in text
    assert re.search(r'<script[^>]+src="/static/hero\.js(?:\?[^"]*)?"', text)

    lt = await client.get("/", params={"lang": "lt"})
    assert lt.status_code == 200
    assert "Nuskaituokite naują QR kodą" in lt.text
    assert "Patikrinkite ir sumokėkite telefone" in lt.text

async def test_demo_issues_a_signed_code_and_refuses_the_second_use(client):
    await make_org()
    response = await client.post("/api/demo/code")
    assert response.status_code == 200, response.text
    body = response.json()
    for field in (
        "organisation", "location", "kiosk", "amount_minor", "reference",
        "issued_at", "expires_at", "nonce", "key_id", "address", "qr_url",
    ):
        assert body[field], field
    assert body["address"].startswith("http://localhost:8000/pay/")
    assert body["expires_at"] - body["issued_at"] == 90

    image = await client.get(body["qr_url"])
    assert image.status_code == 200
    assert image.headers["content-type"].startswith("image/svg+xml")

    second = await client.post("/api/demo/reuse", json={"address": body["address"]})
    assert second.status_code == 200
    assert second.json()["accepted"] is False
    assert second.json()["reason"] == "used"
    assert second.json()["message"] == "This code has already been used."


async def test_demo_reuse_refuses_malformed_json_bodies(client):
    for payload in (
        [1, 2], "abc", 5, {"address": 123}, {"address": None}, {"address": ["x"]},
    ):
        response = await client.post("/api/demo/reuse", json=payload)
        assert response.status_code == 400, response.text


async def test_demo_reuse_refuses_a_foreign_address(client):
    await make_org()
    response = await client.post(
        "/api/demo/reuse", json={"address": "http://localhost:8000/pay/AAAA.BBBB"}
    )
    assert response.status_code == 400
