"""The landing page is a real interface: it issues and consumes a real code."""

from conftest import make_org


async def test_landing_page_has_the_required_copy(client):
    page = await client.get("/")
    assert page.status_code == 200
    text = page.text
    assert "Signum" in text
    assert "Signet" not in text
    assert "Every payment code, signed by the business that shows it." in text
    assert "Open an account" in text
    assert "See how a scan works" in text
    assert "Signed with ECDSA P-256" in text
    assert "90-second lifetime" in text
    assert "One use only" in text
    assert "Separate data per organisation" in text
    assert "A sticker that sends the phone elsewhere" in text
    assert "Three steps at the counter" in text
    assert "The shop makes the code" in text
    assert "Inside Signum" in text
    assert "The kiosk screen" in text
    assert "The merchant console" in text
    assert "Why the code can be trusted" in text
    assert "The shop holds the key" in text
    assert "Open an account and make your first code." in text
    assert "Pricing" not in text
    assert "Free for every shop" not in text
    assert "Do you ever see a card number?" not in text
    assert "EUR 19" not in text and "EUR 49" not in text
    assert "per month" not in text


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
