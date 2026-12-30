"""Preset-only kiosks: hide custom entry, enforce presets on the server.

Modes covered: fixed price, presets only, presets + custom, custom only.
The 90-second QR expiry and the existing customer next-step wording stay.
"""

import re
import time
from pathlib import Path

from sqlalchemy import func, select

from conftest import csrf, first_location, kiosk_headers, make_org, signin

ROOT = Path(__file__).resolve().parent.parent

PRESET_FIELDS = {
    "amount_mode": "customer",
    "allow_custom_amount": "0",
    "show_presets": "1",
    "preset_label_1": "Printing",
    "preset_amount_1": "3.00",
    "preset_label_2": "Printing and binding",
    "preset_amount_2": "6.00",
    "max_amount": "20.00",
}


async def enrol(client, location_id, name="Preset kiosk", **fields):
    token = csrf((await client.get("/app/locations")).text)
    data = {"name": name, "csrf": token}
    data.update(fields)
    response = await client.post(f"/app/locations/{location_id}/kiosks/new", data=data)
    assert response.status_code == 200, response.text
    kiosk_id = re.search(r"<code>([A-Z0-9]{12})</code>", response.text).group(1)
    secret = re.search(r"<code>(ksk_[^<]+)</code>", response.text).group(1)
    return kiosk_id, secret, response


async def issue(client, kiosk_id, secret, amount, description=None):
    return await client.post(
        "/kiosk/api/codes",
        json={"amount_minor": amount, "currency": "EUR", "description": description},
        headers=kiosk_headers(kiosk_id, secret),
    )


async def request_count():
    from app.db import SessionLocal
    from app.models import PaymentRequest

    async with SessionLocal() as session:
        return (
            await session.execute(select(func.count()).select_from(PaymentRequest))
        ).scalar_one()


async def test_preset_only_kiosk_config_api_and_page(client, db):
    from app.models import Kiosk

    await make_org()
    await signin(client)
    location_id = await first_location(client)
    kiosk_id, secret, _ = await enrol(client, location_id, **PRESET_FIELDS)

    stored = await db.get(Kiosk, kiosk_id)
    assert stored.allow_custom_amount is False
    assert stored.amount_presets == [
        {"label": "Printing", "amount_minor": 300},
        {"label": "Printing and binding", "amount_minor": 600},
    ]

    me = await client.get("/kiosk/api/me", headers=kiosk_headers(kiosk_id, secret))
    assert me.status_code == 200
    body = me.json()
    assert body["amount_mode"] == "customer"
    assert body["allow_custom_amount"] is False
    assert [preset["amount_minor"] for preset in body["presets"]] == [300, 600]

    page = await client.get(f"/app/kiosks/{kiosk_id}")
    assert "Ready-made price buttons only" in page.text
    assert "Not allowed" in page.text
    assert 'name="allow_custom_amount" value="0"' in page.text
    checkbox = re.search(r"<input[^>]*data-custom-toggle[^>]*>", page.text).group(0)
    assert "checked" not in checkbox
    block = re.search(r"<div[^>]*data-custom-amount-block[^>]*>", page.text).group(0)
    assert "hidden" in block
    assert "typed amount allowed" not in page.text

    # Hidden 0 plus checked 1 switches back to presets + custom.
    token = csrf((await client.get(f"/app/kiosks/{kiosk_id}")).text)
    switched = await client.post(
        f"/app/kiosks/{kiosk_id}/settings",
        data={
            "csrf": token, "amount_mode": "customer",
            "allow_custom_amount": ["0", "1"],
            "show_presets": "1", "preset_label_1": "Printing",
            "preset_amount_1": "3.00", "preset_label_2": "Printing and binding",
            "preset_amount_2": "6.00", "max_amount": "20.00",
        },
    )
    assert switched.status_code == 303, switched.text
    db.expire_all()
    stored = await db.get(Kiosk, kiosk_id)
    assert stored.allow_custom_amount is True
    me = await client.get("/kiosk/api/me", headers=kiosk_headers(kiosk_id, secret))
    assert me.json()["allow_custom_amount"] is True


async def test_preset_only_needs_at_least_one_preset(client):
    await make_org()
    await signin(client)
    location_id = await first_location(client)
    token = csrf((await client.get("/app/locations")).text)
    response = await client.post(
        f"/app/locations/{location_id}/kiosks/new",
        data={
            "name": "No prices kiosk", "csrf": token,
            "amount_mode": "customer", "allow_custom_amount": "0",
        },
    )
    assert response.status_code == 400
    assert "Add at least one price button" in response.text


async def test_preset_only_rejects_tampered_custom_amount_without_qr(client):
    await make_org()
    await signin(client)
    kiosk_id, secret, _ = await enrol(client, await first_location(client), **PRESET_FIELDS)

    before = await request_count()
    for amount in (100, 450, 2000):
        bad = await issue(client, kiosk_id, secret, amount, "Tampered custom amount")
        assert bad.status_code == 409, (amount, bad.text)
        error = bad.json()["error"]
        assert "preset amounts" in error
        assert "staff" not in error.lower()
        assert await request_count() == before

    good = await issue(client, kiosk_id, secret, 300, "Printing")
    assert good.status_code == 200, good.text
    data = good.json()
    assert data["amount_minor"] == 300
    assert data["qr_svg_url"].startswith("/kiosk/qr/")
    assert 80 <= data["expires_at"] - int(time.time()) <= 90
    assert await request_count() == before + 1

    # Customer wording is unchanged.
    wording = "Go back to the kiosk screen and get a new code."
    templates = list((ROOT / "app" / "templates").rglob("*.html"))
    assert any(wording in path.read_text(encoding="utf-8") for path in templates)


async def test_all_four_amount_modes(client):
    await make_org()
    await signin(client)
    location_id = await first_location(client)

    fixed_id, fixed_secret, _ = await enrol(
        client, location_id, "Fixed kiosk",
        amount_mode="fixed", fixed_amount="3.50", fixed_label="Wash and dry",
    )
    assert (await issue(client, fixed_id, fixed_secret, 350)).status_code == 200
    wrong_fixed = await issue(client, fixed_id, fixed_secret, 500)
    assert wrong_fixed.status_code == 409
    assert "fixed amount" in wrong_fixed.json()["error"]
    fixed_me = await client.get("/kiosk/api/me", headers=kiosk_headers(fixed_id, fixed_secret))
    assert fixed_me.json()["amount_mode"] == "fixed"

    preset_only_id, preset_only_secret, _ = await enrol(
        client, location_id, "Presets only kiosk", **PRESET_FIELDS,
    )
    assert (await issue(client, preset_only_id, preset_only_secret, 600)).status_code == 200
    assert (await issue(client, preset_only_id, preset_only_secret, 601)).status_code == 409
    preset_only_me = await client.get(
        "/kiosk/api/me", headers=kiosk_headers(preset_only_id, preset_only_secret)
    )
    assert preset_only_me.json()["allow_custom_amount"] is False

    presets_custom_id, presets_custom_secret, _ = await enrol(
        client, location_id, "Presets and custom kiosk",
        amount_mode="customer", allow_custom_amount="1", show_presets="1",
        preset_label_1="Printing", preset_amount_1="3.00", max_amount="20.00",
    )
    assert (await issue(client, presets_custom_id, presets_custom_secret, 999)).status_code == 200
    both_me = await client.get(
        "/kiosk/api/me", headers=kiosk_headers(presets_custom_id, presets_custom_secret)
    )
    assert both_me.json()["allow_custom_amount"] is True

    custom_id, custom_secret, _ = await enrol(
        client, location_id, "Custom only kiosk",
        amount_mode="customer", allow_custom_amount="1",
    )
    assert (await issue(client, custom_id, custom_secret, 777, "Coffee")).status_code == 200
    custom_me = await client.get("/kiosk/api/me", headers=kiosk_headers(custom_id, custom_secret))
    assert custom_me.json()["presets"] == []
    assert custom_me.json()["allow_custom_amount"] is True


def test_kiosk_templates_and_scripts_have_preset_only_controls():
    fields = (ROOT / "app/templates/dash/_kiosk_fields.html").read_text(encoding="utf-8")
    settings_js = (ROOT / "app/static/kiosk_settings.js").read_text(encoding="utf-8")
    kiosk_js = (ROOT / "app/static/kiosk.js").read_text(encoding="utf-8")
    css = (ROOT / "app/static/app.css").read_text(encoding="utf-8")
    for needle in (
        'name="allow_custom_amount" value="0"', "data-custom-toggle",
        "data-custom-amount-block", "Let the customer type their own amount",
    ):
        assert needle in fields, needle
    for needle in (
        "data-custom-toggle", "data-custom-amount-block",
        "presetToggle.required", "customToggle.required", "presetButtons",
    ):
        assert needle in settings_js, needle
    for needle in (
        "function customAmountAllowed()", 't("presetOnly")',
        "kiosk-choices-presets-only", "if (customAllowed && presets.length)",
        'hintTapPresetOnly: "Tap an amount, then show your code."',
    ):
        assert needle in kiosk_js, needle
    assert ".kiosk-choices-presets-only .kiosk-choice:last-child:nth-child(odd)" in css
