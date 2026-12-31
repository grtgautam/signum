"""First-time TOTP setup must land on the dashboard with one sign-in.

The tests apply Set-Cookie headers in wire order like a real browser
(a later deletion removes the cookie), because httpx's cookie jar kept
the fresh form CSRF cookie even when the response deleted it. That hid
the bug where confirming the first valid code deleted the CSRF cookie
of the recovery-codes page, so "I saved them, continue" came back with
"That form has expired. Reload the page and try again."
"""

import base64
import re

import httpx
from sqlalchemy import select

from conftest import BASE, PASSWORD, csrf, make_org

from app.db import SessionLocal
from app.ids import new_id
from app.main import app
from app.models import Organisation, RecoveryCode, User
from app.security import totp as totp_security

SECRET = b"12345678901234567890"


class BrowserCookies:
    """A tiny strict cookie jar: Set-Cookie headers apply in order."""

    def __init__(self):
        self.jar: dict[tuple[str, str], str] = {}

    def apply(self, response) -> None:
        for header in response.headers.get_list("set-cookie"):
            parts = [part.strip() for part in header.split(";")]
            name, _, value = parts[0].partition("=")
            value = value.strip('"')
            attrs: dict[str, str] = {}
            for part in parts[1:]:
                key, _, val = part.partition("=")
                attrs[key.strip().lower()] = val.strip()
            path = attrs.get("path", "/")
            doomed = attrs.get("max-age") == "0" or value == ""
            if doomed:
                # A real browser removes the cookie in header order.
                self.jar.pop((name, path), None)
            else:
                self.jar[(name, path)] = value

    def header(self, request_path: str) -> dict[str, str]:
        pairs = []
        for (name, path), value in self.jar.items():
            if path == "/" or request_path == path or request_path.startswith(path.rstrip("/") + "/"):
                pairs.append(f"{name}={value}")
        return {"Cookie": "; ".join(pairs)} if pairs else {}

    def get(self, name: str, path: str = "/"):
        return self.jar.get((name, path))


async def bget(client: httpx.AsyncClient, jar: BrowserCookies, path: str):
    response = await client.get(path, headers=jar.header(path), follow_redirects=False)
    client.cookies.clear()
    jar.apply(response)
    return response


async def bpost(client: httpx.AsyncClient, jar: BrowserCookies, path: str, data: dict):
    response = await client.post(
        path, data=data, headers=jar.header(path), follow_redirects=False
    )
    client.cookies.clear()
    jar.apply(response)
    return response


def code_for(secret: bytes) -> str:
    return totp_security.code_for_step(secret, totp_security.current_step())


def secret_from_setup_page(text: str) -> bytes:
    secret_text = re.search(r"<code>([A-Z2-7 ]+)</code>", text).group(1)
    raw = secret_text.replace(" ", "")
    return base64.b32decode(raw + "=" * (-len(raw) % 8))


def register_data(email: str, *, kiosk: bool = False) -> dict:
    data = {
        "email": email, "password": PASSWORD, "org_name": "Fresh Org, UAB",
        "business_type": "other", "location_name": "Main location",
        "agree_terms": "1",
    }
    if kiosk:
        data.update({"create_kiosk": "1", "kiosk_name": "Kiosk 1"})
    return data


async def finish_setup_to_dashboard(client, jar):
    """GET setup, confirm the first valid code, continue, then /app."""
    page = await bget(client, jar, "/signin/totp/setup")
    assert page.status_code == 200, page.text
    secret = secret_from_setup_page(page.text)
    confirmed = await bpost(client, jar, "/signin/totp/setup/confirm", {
        "code": code_for(secret), "csrf": csrf(page.text),
    })
    assert confirmed.status_code == 200, confirmed.text
    assert "Save your recovery codes" in confirmed.text
    # The fresh form CSRF cookie issued for the recovery-codes page must
    # survive the response in browser order (regression: it was deleted).
    hidden = csrf(confirmed.text)
    assert (jar.get("fcsrf") or "").split(".", 1)[0] == hidden
    assert "." in jar.get("fcsrf")
    # No full session exists before the recovery codes step is finished.
    assert jar.get("sess") is None
    assert jar.get("totp_pending")
    before = await bget(client, jar, "/app")
    assert before.status_code == 303, before.text
    done = await bpost(client, jar, "/signin/totp/setup/continue", {"csrf": hidden})
    assert done.status_code == 303, done.text
    assert done.headers["location"] == "/app"
    assert jar.get("sess")
    assert jar.get("totp_pending") is None
    dashboard = await bget(client, jar, "/app")
    assert dashboard.status_code == 200, dashboard.text
    return dashboard


async def test_register_with_kiosk_then_first_code_lands_on_dashboard(client):
    jar = BrowserCookies()
    page = await bget(client, jar, "/register")
    assert page.status_code == 200
    response = await bpost(client, jar, "/register", {
        **register_data("fresh-owner@example.test", kiosk=True),
        "csrf": csrf(page.text),
    })
    assert response.status_code == 200, response.text
    assert "Save your kiosk sign-in code" in response.text
    # The pending-login cookie is not a full session.
    assert jar.get("sess") is None
    assert jar.get("totp_pending")
    dashboard = await finish_setup_to_dashboard(client, jar)
    assert "Fresh Org, UAB" in dashboard.text


async def test_register_without_kiosk_then_first_code_lands_on_dashboard(client):
    jar = BrowserCookies()
    page = await bget(client, jar, "/register")
    response = await bpost(client, jar, "/register", {
        **register_data("fresh-no-kiosk@example.test"), "csrf": csrf(page.text),
    })
    assert response.status_code == 303, response.text
    assert response.headers["location"] == "/signin/totp/setup"
    assert jar.get("totp_pending")
    dashboard = await finish_setup_to_dashboard(client, jar)
    assert "Fresh Org, UAB" in dashboard.text
    async with SessionLocal() as db:
        user = (await db.execute(
            select(User).where(User.email == "fresh-no-kiosk@example.test")
        )).scalar_one()
        assert user.totp_enabled
        org = (await db.execute(select(Organisation))).scalars().first()
        assert org is not None


async def test_existing_account_without_2fa_first_login_lands_on_dashboard(client):
    info = await make_org(email="no2fa@example.test", totp=False)
    jar = BrowserCookies()
    page = await bget(client, jar, "/signin")
    response = await bpost(client, jar, "/signin", {
        "email": info["email"], "password": PASSWORD, "csrf": csrf(page.text),
    })
    assert response.status_code == 303, response.text
    assert response.headers["location"] == "/signin/totp/setup"
    assert jar.get("sess") is None
    dashboard = await finish_setup_to_dashboard(client, jar)
    assert "Evertas, UAB" in dashboard.text


async def test_recovery_code_completion_lands_on_dashboard(client):
    info = await make_org()
    recovery = "ABCD-EFGH-JKMN"
    async with SessionLocal() as db:
        db.add(RecoveryCode(
            id=new_id(), user_id=info["user_id"],
            code_hash=totp_security.recovery_hash(recovery),
        ))
        await db.commit()
    jar = BrowserCookies()
    page = await bget(client, jar, "/signin")
    response = await bpost(client, jar, "/signin", {
        "email": info["email"], "password": PASSWORD, "csrf": csrf(page.text),
    })
    assert response.status_code == 303, response.text
    assert response.headers["location"] == "/signin/totp"
    assert jar.get("sess") is None
    assert jar.get("totp_pending")
    page = await bget(client, jar, "/signin/totp")
    assert page.status_code == 200
    done = await bpost(client, jar, "/signin/totp", {
        "code": recovery, "csrf": csrf(page.text),
    })
    assert done.status_code == 303, done.text
    assert done.headers["location"] == "/app"
    assert jar.get("sess")
    assert jar.get("totp_pending") is None
    dashboard = await bget(client, jar, "/app")
    assert dashboard.status_code == 200, dashboard.text
    assert "Evertas, UAB" in dashboard.text
