"""SEC-09 and SEC-10: CSRF, cookie flags, security headers, and no card field anywhere."""

import re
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
    # Password step: only the pending TOTP cookie, no session yet.
    pending = await signin_attempt(
        client, "owner@example.test", "correct horse battery staple", follow_redirects=False
    )
    assert pending.headers["location"] == "/signin/totp"
    # The session cookie is only cleared, never issued, at this step.
    assert 'sess=""' in pending.headers["set-cookie"]
    # After the mandatory code step, the session cookie itself.
    from conftest import complete_totp
    response = await complete_totp(client, pending, "owner@example.test")
    cookie = response.headers["set-cookie"].lower()
    assert "sess=" in cookie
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


def test_csp_has_no_executable_inline_scripts_in_templates():
    """script-src 'self' would block inline JS; none may be left in a template."""
    for path in TEMPLATES.rglob("*.html"):
        text = path.read_text()
        for match in re.finditer(r"<script\b([^>]*)>(.*?)</script>", text, re.S | re.I):
            attrs, body = match.groups()
            if "src=" in attrs or 'type="application/json"' in attrs:
                continue
            assert not body.strip(), f"{path.name} has an executable inline script"
    signin = (TEMPLATES / "auth" / "signin.html").read_text()
    ops = (TEMPLATES / "operator" / "list.html").read_text()
    assert 'src="/static/ui.js' in signin and "data-toggle-password" in signin
    assert 'src="/static/ui.js' in ops and "data-ops-link" in ops


async def test_private_auth_operator_invite_and_kiosk_api_are_no_store(client):
    for path in ("/signin", "/register", "/signout", "/invite/not-a-token"):
        response = await client.get(path)
        assert response.headers.get("cache-control") == "no-store", path
    for path in ("/ops", "/operator", "/kiosk/api/me"):
        response = await client.get(path, follow_redirects=False)
        assert response.headers.get("cache-control") == "no-store", path


async def test_app_and_pay_pages_are_no_store(client):
    """Console and payment pages must never sit in a browser/proxy cache."""
    await make_org()
    await signin(client)
    for path in ("/app", "/app/kiosks", "/app/settings"):
        response = await client.get(path)
        assert response.status_code == 200, path
        assert response.headers["cache-control"] == "no-store", path

    # Payment pages too, including a refusal and the empty session page.
    for path in ("/pay/session", "/pay/not-a-real-code", "/p/session"):
        response = await client.get(path)
        assert response.headers["cache-control"] == "no-store", path

    # Public pages are not forced no-store by this rule.
    public = await client.get("/")
    assert public.headers.get("cache-control") != "no-store"
