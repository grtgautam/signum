"""SEC-09 and SEC-10: CSRF, cookie flags, security headers, and no card field anywhere."""

from pathlib import Path

from conftest import make_org, signin, signin_attempt

TEMPLATES = Path(__file__).resolve().parents[1] / "app" / "templates"


async def test_sec_09_a_post_without_csrf_is_refused(client):
    await make_org()
    await signin(client)
    response = await client.post("/app/locations", data={"name": "No token"})
    assert response.status_code == 400
    assert "expired" in response.text


async def test_sec_09_session_cookie_flags(client):
    await make_org()
    response = await signin_attempt(
        client, "owner@example.test", "correct horse battery staple", follow_redirects=False
    )
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie
    assert "samesite=lax" in cookie


async def test_sec_10_security_headers(client):
    response = await client.get("/")
    assert "default-src 'self'" in response.headers["content-security-policy"]
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["x-request-id"]


def test_sec_12_no_card_field_exists():
    for path in TEMPLATES.rglob("*.html"):
        text = path.read_text().lower()
        # The landing FAQ says the words "card number"; what must not exist is a
        # form field that could collect one. Field names and CVV markers are the
        # real check, and the gateway is simulated.
        for forbidden in ("cvv", "cvc", 'name="pan"', "card_number", 'name="card'):
            assert forbidden not in text, f"{path.name} contains {forbidden}"
