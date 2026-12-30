"""Onboarding/dashboard config UX: shown-once secret tools, wizard error
steps, checklist v2, nav/flash, role cards + pending invites, owner plan
mirror, and kiosk edit preserving typed values. Templates/routes only;
no auth security logic is exercised beyond the existing helpers."""

import re
from pathlib import Path

from conftest import (
    PASSWORD, csrf, enrol_kiosk, first_location, make_org, signin,
    signin_attempt,
)

STATIC = Path(__file__).parent.parent / "app" / "static"


def test_secret_tools_script_offers_copy_download_print_and_gate():
    script = (STATIC / "secret_tools.js").read_text()
    for needle in ("data-copy-target", "data-download-target", "data-print-page",
                   "data-save-gate", "data-gated-by", "Blob"):
        assert needle in script
    wizard = (STATIC / "register_wizard.js").read_text()
    # Template change confirms before overwriting edits; review is full.
    assert "window.confirm" in wizard and "keep your edits" in wizard
    for needle in ("Account email", "Price buttons", "Maximum amount",
                   "Free plan label", "data-initial-step"):
        assert needle in wizard
    assert "simulated" not in wizard.lower()
    kiosk = (STATIC / "kiosk_settings.js").read_text()
    assert "data-save-summary" in kiosk and "window.confirm" in kiosk


def test_kiosk_form_error_and_unsaved_discard_controls_exist():
    from pathlib import Path as _Path
    templates = _Path(__file__).parent.parent / "app" / "templates"
    new_tpl = (templates / "dash" / "kiosk_new.html").read_text()
    edit_tpl = (templates / "dash" / "kiosk.html").read_text()
    layout = (templates / "dash" / "layout.html").read_text()
    for tpl in (new_tpl, edit_tpl):
        assert 'data-form-error' in tpl
        assert 'role="alert"' in tpl
        assert "novalidate" in tpl
    assert 'id="unsaved-dialog"' in layout
    # The dialog must exist before content scripts run so the guard can bind it.
    assert layout.index('id="unsaved-dialog"') < layout.index('<div class="app">')
    assert 'id="unsaved-discard"' in layout and "Discard and leave" in layout
    assert 'id="unsaved-stay"' in layout
    script = (STATIC / "kiosk_settings.js").read_text()
    assert "showFormError" in script and "form.checkValidity" in script
    assert "unsavedDiscard" in script and "unsaved-dialog" in script
    assert "window.location.href = href" in script
    assert "data-copy=\"{{ secret }}\"" in new_tpl
    assert "data-copy=\"{{ secret }}\"" in edit_tpl


async def test_kiosk_create_validation_error_is_visible(client):
    await make_org()
    await signin(client)
    location_id = await first_location(client)
    page = await client.get(f"/app/locations/{location_id}/kiosks/new")
    assert page.status_code == 200
    assert 'data-form-error' in page.text
    bad = await client.post(
        f"/app/locations/{location_id}/kiosks/new",
        data={
            "csrf": csrf(page.text), "name": "Validation test kiosk",
            "context_type": "none", "amount_mode": "fixed",
            "fixed_label": "Parking", "fixed_amount": "not-a-price",
        },
    )
    assert bad.status_code == 400
    assert 'class="banner banner-danger"' in bad.text
    assert "role=\"alert\"" in bad.text
    assert "fixed amount" in bad.text.lower() or "3.50" in bad.text


async def test_register_page_warns_no_email_reset_and_reviews_plan(client):
    page = await client.get("/register")
    assert page.status_code == 200
    assert "Create organisation account" in page.text
    assert "Check this email twice" in page.text
    assert "No email password reset yet" in page.text
    assert "Free</strong> plan label" in page.text
    assert "proposal only; no billing is connected" in page.text
    assert "billing is simulated" not in page.text
    assert "Kiosk payments are simulated" not in page.text
    assert "mandatory two-factor setup" in page.text
    assert 'data-initial-step="1"' in page.text


async def test_register_error_reopens_its_step_with_answers_kept(client):
    page = await client.get("/register")
    bad = await client.post(
        "/register",
        data={
            "csrf": csrf(page.text), "agree_terms": "1",
            "email": "kept@example.test",
            "password": PASSWORD, "org_name": "Kept, UAB",
            "business_type": "cafe", "location_name": "Cafe, Kaunas",
            "create_kiosk": "1", "kiosk_name": "My cafe kiosk",
            "context_type": "order_number", "context_label": "Order no",
            "max_amount": "15.00",
            "preset_label": ["Espresso"], "preset_amount": ["not-a-price"],
        },
        follow_redirects=False,
    )
    assert bad.status_code == 400
    # Kiosk-step error reopens step 4, not step 1, with context preserved.
    assert 'data-initial-step="4"' in bad.text
    assert 'data-has-error="1"' in bad.text
    assert 'value="kept@example.test"' in bad.text
    assert 'value="My cafe kiosk"' in bad.text
    assert 'value="Order no"' in bad.text
    assert 'value="15.00"' in bad.text
    assert re.search(r'<option value="order_number" selected>', bad.text)
    # Password is never echoed back; the page says to type it again.
    assert PASSWORD not in bad.text
    assert "type it again" in bad.text


def test_register_step_mapping():
    from app.routes.auth import _register_step

    assert _register_step("Enter a valid email address.") == 1
    assert _register_step("Choose a password that is not a common one.") == 1
    assert _register_step("That organisation name is reserved for the demo.") == 2
    assert _register_step("Choose a logo file.") == 2
    assert _register_step("The first location must be 1 to 120 characters.") == 3
    assert _register_step("The kiosk name must be 1 to 120 characters.") == 4
    assert _register_step(None) == 1


async def test_totp_setup_copy_key_same_phone_expiry_and_recovery_gate(client):
    await make_org(totp=False)
    response = await signin_attempt(
        client, "owner@example.test", PASSWORD, follow_redirects=False
    )
    assert response.headers["location"] == "/signin/totp/setup"
    page = await client.get("/signin/totp/setup")
    assert "Copy the key" in page.text
    assert "Same phone?" in page.text
    assert "Expires in 10 minutes" in page.text
    assert "Five wrong codes lock entry for 15 minutes" in page.text

    from app.security import totp as totp_security

    secret_text = re.search(r"<code>([A-Z2-7 ]+)</code>", page.text).group(1)
    import base64

    raw = secret_text.replace(" ", "")
    secret = base64.b32decode(raw + "=" * (-len(raw) % 8))
    code = totp_security.code_for_step(secret, totp_security.current_step())
    confirmed = await client.post(
        "/signin/totp/setup/confirm",
        data={"code": code, "csrf": csrf(page.text)}, follow_redirects=False,
    )
    assert confirmed.status_code == 200
    for needle in ("Copy codes", "Download .txt", "data-print-page",
                   'data-save-gate="recovery-saved"', "required",
                   'data-gated-by="recovery-saved"', "no email reset"):
        assert needle in confirmed.text, needle


async def test_totp_code_field_allows_recovery_keyboard_and_states_limits(client):
    await make_org()
    response = await signin_attempt(
        client, "owner@example.test", PASSWORD, follow_redirects=False
    )
    assert response.headers["location"] == "/signin/totp"
    page = await client.get("/signin/totp")
    assert 'inputmode="numeric"' not in page.text
    assert 'autocapitalize="characters"' in page.text
    assert "XXXX-XXXX-XXXX" in page.text
    assert "within 5 minutes" in page.text
    assert "Five wrong codes lock entry for 15 minutes" in page.text


async def test_register_kiosk_secret_screen_tools_connect_steps_and_gate(client):
    page = await client.get("/register")
    response = await client.post(
        "/register",
        data={
            "csrf": csrf(page.text), "agree_terms": "1",
            "email": "secret@example.test",
            "password": PASSWORD, "org_name": "Secret, UAB",
            "business_type": "parking", "location_name": "Parking, Kaunas",
            "create_kiosk": "1", "kiosk_name": "Gate kiosk",
            "context_type": "parking_plate", "context_label": "Vehicle plate",
            "preset_label": ["Hour"], "preset_amount": ["5.00"],
        },
        follow_redirects=False,
    )
    assert response.status_code == 200
    for needle in ("Copy id, secret and address", "Download .txt",
                   "Connect the kiosk", "Keep that browser tab open",
                   'data-save-gate="kiosk-secret-saved"',
                   'data-gated-by="kiosk-secret-saved"',
                   "secret_tools.js"):
        assert needle in response.text, needle


async def test_dashboard_nav_groups_names_highlights_and_saved_flash(client):
    await make_org()
    await signin(client)
    users = await client.get("/app/users")
    assert users.status_code == 200
    for needle in ("Daily", "Setup", "Organisation", "Staff &amp; roles",
                   "Organisation settings"):
        assert needle in users.text, needle
    assert re.search(
        r'href="/app/users" class="active" aria-current="page"', users.text
    )
    location_id = await first_location(client)
    kiosk_id, _secret = await enrol_kiosk(client, location_id)
    kiosk_page = await client.get(f"/app/kiosks/{kiosk_id}")
    assert re.search(
        r'href="/app/kiosks" class="active" aria-current="page"', kiosk_page.text
    )
    # Allowlisted flash only: a made-up code puts no words on the page.
    flashed = await client.get("/app/settings?saved=org-renamed")
    assert "Saved: the organisation name was changed." in flashed.text
    forged = await client.get("/app/settings?saved=hello-attacker")
    assert "hello-attacker" not in forged.text
    # A real rename redirects with the flash code.
    page = await client.get("/app/settings")
    renamed = await client.post(
        "/app/settings/name",
        data={"name": "Renamed, UAB", "csrf": csrf(page.text)},
        follow_redirects=False,
    )
    assert renamed.headers["location"] == "/app/settings?saved=org-renamed"


async def test_checklist_v2_steps_and_second_owner_recommendation(client):
    await make_org()
    await signin(client)
    page = await client.get("/app")
    assert "Getting started" in page.text
    assert "of 4 steps done" in page.text
    assert "Add your first location" in page.text
    assert "Connect the kiosk" in page.text
    assert "Invite a second owner" in page.text
    assert "no email reset" in page.text


async def test_role_cards_pending_invites_and_invite_link_tools(client):
    await make_org()
    await signin(client)
    location_id = await first_location(client)
    page = await client.get("/app/users")
    for needle in ("role-card", "Full control", "Runs the day to day",
                   "Looks, but does not change anything", "Only one owner",
                   "Pending invitations", "No invitations are waiting"):
        assert needle in page.text, needle

    invited = await client.post(
        "/app/users/invite",
        data={"email": "second@example.test", "role": "owner",
              "location_ids": [location_id], "csrf": csrf(page.text)},
    )
    assert invited.status_code == 200
    for needle in ("Copy link", "Download .txt", "second@example.test",
                   "Pending invitations", "pending",
                   "cannot be shown again"):
        assert needle in invited.text, needle
    # The link is not repeated in the pending list on a fresh visit.
    link = re.search(r"/invite/([A-Za-z0-9_-]+)", invited.text).group(1)
    fresh = await client.get("/app/users")
    assert "second@example.test" in fresh.text
    assert link not in fresh.text


async def test_owner_plan_usage_mirror_is_honest(client):
    await make_org()
    await signin(client)
    page = await client.get("/app/settings")
    assert page.status_code == 200
    for needle in ("Plan and usage", "Free", "proposal only",
                   "simulated, not billed", "not enforced",
                   "Estimated monthly price (proposal, simulated, not billed)",
                   "Active locations (in your estimate)",
                   "Only the operator can change the plan label"):
        assert needle in page.text, needle
    assert "Codes this month" not in page.text
    assert "annual-billing" not in page.text
    assert "SLA" not in page.text
    assert "no real money moves" not in page.text.lower()


async def test_kiosk_edit_error_preserves_typed_values_and_preview_header(client):
    await make_org()
    await signin(client)
    location_id = await first_location(client)
    kiosk_id, _secret = await enrol_kiosk(client, location_id, name="Typed kiosk")
    page = await client.get(f"/app/kiosks/{kiosk_id}")
    # Preview header mirrors the real screen: org, location, EN/LT.
    for needle in (        "data-preview-org", "Evertas, UAB", "✓ EN", "Lietuvių",
                   "Enter amount", "data-save-summary"):
        assert needle in page.text, needle
    assert 'data-form-dirty="0"' in page.text
    assert "All changes saved" in page.text
    assert "disabled" in re.search(r"<button[^>]*data-save-button[^>]*>", page.text).group(0)

    refused = await client.post(
        f"/app/kiosks/{kiosk_id}/settings",
        data={
            "csrf": csrf(page.text), "amount_mode": "customer",
            "show_presets": "1", "preset_label_1": "My typed preset",
            "preset_amount_1": "4.50", "max_amount": "not-a-price",
            "context_type": "custom", "context_label": "Locker no",
            "background_scene": "cafe",
        },
    )
    assert refused.status_code == 400
    # Typed values come back; the stored (empty) settings do not overwrite.
    assert 'value="My typed preset"' in refused.text
    assert 'value="4.50"' in refused.text
    assert 'value="not-a-price"' in refused.text
    assert 'value="Locker no"' in refused.text
    assert re.search(r'name="context_type" value="custom"[^>]*checked', refused.text)
    assert re.search(r'name="background_scene" value="cafe"[^>]*checked', refused.text)
    assert 'data-form-dirty="1"' in refused.text
    assert "All changes saved" not in refused.text
    assert "Unsaved changes" in refused.text
    assert "disabled" not in re.search(r"<button[^>]*data-save-button[^>]*>", refused.text).group(0)


async def test_kiosk_secret_screen_after_enrol_has_tools_and_gate(client):
    await make_org()
    await signin(client)
    location_id = await first_location(client)
    page = await client.get(f"/app/locations/{location_id}/kiosks/new")
    created = await client.post(
        f"/app/locations/{location_id}/kiosks/new",
        data={"name": "Secret kiosk", "csrf": csrf(page.text)},
    )
    assert created.status_code == 200
    for needle in ("Copy id, secret and address", "Download .txt",
                   "Connect the kiosk", 'data-save-gate="kiosk-secret-saved"',
                   "Open kiosk settings", "Open kiosk screen"):
        assert needle in created.text, needle
