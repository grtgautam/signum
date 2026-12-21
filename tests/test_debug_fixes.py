"""Focused regression tests for the debugging and UI pass.

Covers the sign-in next destination (and its open-redirect guard), the
TOTP amr kept when choosing an organisation, the picture-removal
confirmation, the refused-page wording, and the kiosk preview markup.
"""

from pathlib import Path

from starlette.requests import Request

from app.db import SessionLocal
from app.ids import new_id
from app.models import Membership
from app.security import totp as totp_security
from app.settings import get_settings
from app.templating import templates
from conftest import (
    PASSWORD, csrf, enrol_kiosk, first_location, form_csrf, make_org,
    signin, signin_attempt,
)

SECRET = b"12345678901234567890"
ROOT = Path(__file__).resolve().parent.parent


def _code():
    return totp_security.code_for_step(SECRET, totp_security.current_step())


async def _post_signin(client, email, password, next_value):
    token = await form_csrf(client, "/signin?next=" + next_value)
    return await client.post(
        "/signin",
        data={"email": email, "password": password, "csrf": token,
              "next": next_value},
        follow_redirects=False,
    )


async def test_signin_honours_next_staff_check_after_totp(client):
    await make_org()
    response = await _post_signin(client, "owner@example.test", PASSWORD, "/staff-check")
    assert response.status_code == 303
    assert response.headers["location"] == "/signin/totp"
    token = await form_csrf(client, "/signin/totp")
    done = await client.post(
        "/signin/totp", data={"code": _code(), "csrf": token},
        follow_redirects=False,
    )
    assert done.status_code == 303
    assert done.headers["location"] == "/staff-check"
    assert (await client.get("/staff-check")).status_code == 200


async def test_signin_next_rejects_external_and_protocol_relative(client):
    await make_org()
    page = await client.get("/signin?next=https://evil.example/path")
    assert 'name="next" value="/app"' in page.text
    response = await _post_signin(
        client, "owner@example.test", PASSWORD, "//evil.example/path"
    )
    assert response.status_code == 303
    token = await form_csrf(client, "/signin/totp")
    done = await client.post(
        "/signin/totp", data={"code": _code(), "csrf": token},
        follow_redirects=False,
    )
    assert done.headers["location"] == "/app"


async def test_signin_error_keeps_next_hidden_field(client):
    await make_org()
    response = await _post_signin(
        client, "owner@example.test", "wrong password", "/staff-check"
    )
    assert response.status_code == 400
    assert 'name="next" value="/staff-check"' in response.text


async def test_choose_organisation_keeps_totp_amr_for_trusted_device(client):
    info = await make_org()
    other = await make_org(email="other@example.test", org_name="Krantas, UAB")
    async with SessionLocal() as session:
        session.add(Membership(
            id=new_id(), organisation_id=other["org_id"],
            user_id=info["user_id"], role="owner",
        ))
        await session.commit()
    response = await signin_attempt(client, info["email"], PASSWORD,
                                    follow_redirects=False)
    assert response.headers["location"] == "/signin/totp"
    token = await form_csrf(client, "/signin/totp")
    code_response = await client.post(
        "/signin/totp", data={"code": _code(), "csrf": token},
        follow_redirects=False,
    )
    assert code_response.headers["location"] == "/signin/choose"
    page = await client.get("/signin/choose")
    chosen = await client.post(
        "/signin/choose",
        data={"organisation_id": other["org_id"], "csrf": csrf(page.text)},
        follow_redirects=False,
    )
    assert chosen.headers["location"] == "/app"

    check_page = await client.get("/staff-check")
    assert check_page.status_code == 200
    enrolled = await client.post(
        "/staff-check/device",
        data={"label": "Counter tablet", "csrf": csrf(check_page.text)},
        follow_redirects=False,
    )
    assert enrolled.status_code == 200, enrolled.text
    assert client.cookies.get("sc_device")


async def test_background_remove_without_picture_does_not_claim_removed(client):
    await make_org()
    await signin(client)
    location_id = await first_location(client)
    kiosk_id, _secret = await enrol_kiosk(client, location_id)
    page = await client.get(f"/app/kiosks/{kiosk_id}")
    token = csrf(page.text)
    removed = await client.post(
        f"/app/kiosks/{kiosk_id}/background/remove",
        data={"csrf": token}, follow_redirects=False,
    )
    assert removed.status_code == 303
    assert "saved=" not in removed.headers["location"]


def test_refused_unknown_outcome_text_does_not_repeat():
    request = Request({
        "type": "http", "method": "GET", "path": "/pay/abc",
        "query_string": b"", "headers": [],
    })
    text = templates.env.get_template("pay/refused.html").render(
        request=request, settings=get_settings(), detail="already-started",
        line1="This payment has already started.", line2="Do not pay again.",
    )
    assert "if the result does not change, keep this screen." in text
    assert "if the result does not change, check the kiosk screen" not in text


async def test_non_print_custom_context_uses_neutral_cards(client):
    await make_org()
    await signin(client)
    page = await client.get(f"/app/locations/{await first_location(client)}/kiosks/new")
    created = await client.post(
        f"/app/locations/{await first_location(client)}/kiosks/new",
        data={"name": "Locker kiosk", "csrf": csrf(page.text),
              "amount_mode": "customer", "context_type": "custom",
              "context_label": "Locker code", "background_scene": ""},
    )
    assert created.status_code == 200
    kiosk_id = created.text.split("<dt>Kiosk ID</dt><dd><code>", 1)[1].split("</code>", 1)[0]
    edit = await client.get(f"/app/kiosks/{kiosk_id}")
    assert "Something else" in edit.text
    assert ">Job code<" not in edit.text
    assert 'value="Locker code"' in edit.text


def test_kiosk_preview_markup_and_layout_rules():
    fields = (ROOT / "app/templates/dash/_kiosk_fields.html").read_text(encoding="utf-8")
    settings_js = (ROOT / "app/static/kiosk_settings.js").read_text(encoding="utf-8")
    css = (ROOT / "app/static/app.css").read_text(encoding="utf-8")
    assert "data-preview-steps" in fields
    assert "data-preview-question" in fields
    assert "data-preview-steps" in settings_js
    assert "data-preview-question" in settings_js
    # Changing the context type clears words written for the old type.
    assert "type !== lastContextType" in settings_js
    assert 'labelInput.value = ""' in settings_js
    # The edit page must not bury the preview under the whole form.
    assert ".kiosk-admin .kiosk-wizard { grid-template-columns: minmax(0, 1fr); }" not in css
    assert ".kiosk-admin .kiosk-preview-wrap { position: static" not in css
