"""Cleanup pass regressions: business-type-only onboarding wording, step-1
email check, the staff-check link in the Staff section, and SEO routes."""

import re
from pathlib import Path

import httpx
import pytest

from conftest import (
    BASE, PASSWORD, csrf, first_location, make_org, signin,
)

from app.main import app
from app.security import limits

ROOT = Path(__file__).parent.parent
STATIC = ROOT / "app" / "static"


def _register_error_page(client_page):
    return client_page


async def _rerender_register(client, business_type):
    page = await client.get("/register")
    response = await client.post(
        "/register",
        data={
            "csrf": csrf(page.text),
            "agree_terms": "1",
            "email": "not-an-email",
            "password": PASSWORD,
            "org_name": "Test, UAB",
            "business_type": business_type,
            "location_name": "Test place",
        },
        follow_redirects=False,
    )
    assert response.status_code == 400
    return response.text


def _step_three_and_four(html):
    start = html.index('data-step="3"')
    end = html.index('data-step="5"')
    return html[start:end]


async def test_register_wizard_shows_only_the_chosen_type_wording(client):
    parking = _step_three_and_four(await _rerender_register(client, "parking"))
    assert "Parking, Kaunas" in parking
    assert "Vehicle plate" in parking
    assert "timed parking" in parking
    assert "Order number" not in parking

    cafe = _step_three_and_four(await _rerender_register(client, "cafe"))
    assert "Cafe, Kaunas" in cafe
    assert "Order number" in cafe
    assert "value=\"order_number\"" in cafe
    assert "parking" not in cafe.lower()
    assert "plate" not in cafe.lower()
    assert "ABC 123" not in cafe

    library = _step_three_and_four(await _rerender_register(client, "library"))
    assert "Library, Vilnius" in library
    assert "Print job code" in library
    assert "Job code" in library
    assert "parking" not in library.lower()
    assert "plate" not in library.lower()
    assert "Order number" not in library

    shop = _step_three_and_four(await _rerender_register(client, "shop"))
    assert "Shop, Klaipeda" in shop
    assert "Nothing extra" in shop
    assert "parking" not in shop.lower()
    assert "plate" not in shop.lower()
    assert "Order number" not in shop
    assert "Job code" not in shop

    other = _step_three_and_four(await _rerender_register(client, "other"))
    assert "Main location" in other
    assert "Nothing extra" in other
    assert "parking" not in other.lower()
    assert "plate" not in other.lower()
    assert "Order number" not in other
    assert "Job code" not in other


def test_register_wizard_js_templates_are_type_specific():
    script = (STATIC / "register_wizard.js").read_text()
    for key, next_key in (("cafe", "library"), ("library", "shop"),
                          ("shop", "other"), ("other", "parking")):
        start = script.index(f"    {key}: {{")
        end = script.index(f"    {next_key}: {{") if next_key else len(script)
        block = script[start:end].lower()
        assert "parking" not in block, key
        assert "plate" not in block, key
    parking_start = script.index("    parking: {")
    parking_end = script.index("    cafe: {")
    parking_block = script[parking_start:parking_end]
    assert '"Parking 1 hour", "5.00", "60"' in parking_block
    assert '"ABC 123"' not in script.split("    cafe: {")[0].split("    parking: {")[0]
    assert "context_type" in script and "checkEmail" in script


async def test_register_email_check_endpoint_and_inline_hook(client):
    await make_org(email="taken@example.test")
    page = await client.get("/register")
    token = csrf(page.text)
    assert "data-email-error" in page.text
    script = (STATIC / "register_wizard.js").read_text()
    assert "/register/check-email" in script
    assert "This email is already registered. Sign in instead." in script
    assert "register_check" in limits.WINDOWS

    async def check(email, csrf_token=token):
        return await client.post(
            "/register/check-email",
            json={"email": email, "csrf": csrf_token},
        )

    taken = await check("taken@example.test")
    assert taken.status_code == 200
    assert taken.json() == {
        "ok": False, "error": "This email is already registered. Sign in instead.",
    }
    free = await check("free@example.test")
    assert free.status_code == 200
    assert free.json() == {"ok": True}
    bad = await check("not-an-email")
    assert bad.status_code == 200
    assert bad.json()["ok"] is False
    assert "valid email" in bad.json()["error"]

    no_csrf = await check("free@example.test", "wrong-token")
    assert no_csrf.status_code == 400
    assert no_csrf.json()["ok"] is False

    # Final submit still checks a duplicate email and reopens step 1 with
    # the same message, now inline on the email field.
    final = await client.post(
        "/register",
        data={
            "csrf": token, "agree_terms": "1",
            "email": "taken@example.test", "password": PASSWORD,
            "org_name": "Duplicate, UAB", "business_type": "cafe",
            "location_name": "Cafe, Kaunas",
        },
        follow_redirects=False,
    )
    assert final.status_code == 400
    assert "This email is already registered. Sign in instead." in final.text
    assert 'data-initial-step="1"' in final.text
    assert re.search(r'id="email-error"[^>]*role="alert"', final.text)


async def _enrol(client, location_id, name, **fields):
    token = csrf((await client.get("/app/locations")).text)
    data = {"name": name, "csrf": token}
    data.update(fields)
    response = await client.post(f"/app/locations/{location_id}/kiosks/new", data=data)
    assert response.status_code == 200, response.text
    return re.search(r"<code>([A-Z0-9]{12})</code>", response.text).group(1)


def _kiosk_wizard_html(html):
    start = html.index("data-kiosk-wizard")
    end = html.index('class="kiosk-preview-wrap"')
    return html[start:end]


@pytest.mark.parametrize("name,fields,present,absent", [
    ("Parking Kiosk", {
        "context_type": "parking_plate", "context_label": "Vehicle plate",
        "background_scene": "parking",
    }, ["Vehicle plate", "ABC 123", "For parking only."],
     ["Order number", "order 0042", "Job code", "For a library."]),
    ("Cafe Kiosk", {
        "context_type": "order_number", "context_label": "Order number",
        "background_scene": "cafe",
    }, ["Order number", "order 0042", "For a cafe."],
     ["parking", "plate", "ABC 123", "Vehicle plate", "For parking only.",
      "Job code", "For a library."]),
    ("Library Kiosk", {
        "context_type": "custom", "context_label": "Print job code",
        "background_scene": "library",
    }, ["Job code", "For a library."],
     ["parking", "plate", "ABC 123", "Vehicle plate", "For parking only.",
      "Order number", "order 0042"]),
    ("Shop Kiosk", {
        "context_type": "none", "context_label": "",
        "background_scene": "",
    }, ["Nothing extra", "Plain default background"],
     ["parking", "plate", "ABC 123", "Vehicle plate", "For parking only.",
      "Order number", "order 0042", "Job code", "For a library.", "For a cafe."]),
])
async def test_kiosk_settings_show_only_its_type_wording(
    client, name, fields, present, absent
):
    await make_org()
    await signin(client)
    location_id = await first_location(client)
    kiosk_id = await _enrol(client, location_id, name, **fields)
    page = await client.get(f"/app/kiosks/{kiosk_id}")
    assert page.status_code == 200
    wizard = _kiosk_wizard_html(page.text)
    for needle in present:
        assert needle in wizard, needle
    for needle in absent:
        assert needle not in wizard, needle


async def test_staff_section_has_staff_check_link_without_devices(client):
    await make_org()
    await signin(client)
    page = await client.get("/app/users")
    assert page.status_code == 200
    assert "Staff check" in page.text
    assert "Staff-check devices" not in page.text
    assert 'href="/staff-check"' in page.text

    check = await client.get("/app/check")
    assert check.status_code == 200
    assert "Staff check" in check.text
    assert "Staff-check devices" not in check.text
    assert 'href="/staff-check"' in check.text

    token = csrf(check.text)
    gone = await client.post(
        "/staff-check/device",
        data={"csrf": token, "label": "Front desk tablet"},
        follow_redirects=False,
    )
    assert gone.status_code == 404
    again = await client.get("/app/users")
    assert "Front desk tablet" not in again.text
    assert "/app/staff-devices/" not in again.text


async def test_manager_can_open_staff_section_read_only(client):
    from test_staff_check_station import _add_member

    info = await make_org()
    await signin(client)
    location_id = await first_location(client)
    await _add_member(info["org_id"], "manager@example.test", "manager", [location_id])
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url=BASE) as manager:
        await signin(manager, email="manager@example.test", password=PASSWORD)
        page = await manager.get("/app/users")
        assert page.status_code == 200
        assert "Staff check" in page.text
        assert "Staff-check devices" not in page.text
        assert 'href="/staff-check"' in page.text
        assert 'href="/app/users"' in page.text
        assert 'action="/app/users/invite"' not in page.text
        assert "Only an owner can invite staff" in page.text
        # Inviting stays owner-only.
        token = csrf(page.text)
        denied = await manager.post(
            "/app/users/invite",
            data={"email": "new@example.test", "role": "viewer", "csrf": token},
        )
        assert denied.status_code in (403, 404)
