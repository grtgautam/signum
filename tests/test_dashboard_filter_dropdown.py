"""Dashboard filter dropdowns open on click, touch and keyboard.

Security events can be filtered by every event type and cleared back to all
events. Security failures stay in Security events and are not copied to the
Audit log. The same in-page dropdown backs the header Location selector and
the Transactions filters.
"""

from pathlib import Path

from conftest import make_org, signin
from app.services import events

ROOT = Path(__file__).resolve().parent.parent


async def seed_security_events(org_id: str):
    from app.db import SessionLocal

    async with SessionLocal() as session:
        for kind in (
            events.CODE_EXPIRED, events.PAYMENT_CANCELLED,
            events.PAYMENT_DECLINED, events.SIGNIN_FAILED, events.TOTP_FAILED,
        ):
            await events.log(session, type=kind, organisation_id=org_id)
        await session.commit()


async def test_security_events_dropdown_lists_all_types_and_filters(client):
    info = await make_org()
    await signin(client)
    await seed_security_events(info["org_id"])

    page = await client.get("/app/security-events")
    assert page.status_code == 200
    assert 'id="events-type" name="type"' in page.text
    assert 'class="field-label" for="events-type"' in page.text
    assert "/static/ui.js?v=4" in page.text
    for key, label in events.LABELS.items():
        assert f'value="{key}"' in page.text, key
        assert label in page.text, label
    for label in (
        "Expired code", "Code expired unused", "Payment cancelled on the phone",
        "Payment declined", "Failed sign-in", "Wrong sign-in code",
    ):
        assert label in page.text, label
    assert 'value="">All event types</option>' in page.text
    assert "Times are shown in Vilnius time (Europe/Vilnius)." in page.text

    filtered = await client.get("/app/security-events?type=payment_cancelled")
    assert filtered.status_code == 200
    assert events.PLAIN[events.PAYMENT_CANCELLED] in filtered.text
    for kind in (
        events.CODE_EXPIRED, events.PAYMENT_DECLINED,
        events.SIGNIN_FAILED, events.TOTP_FAILED,
    ):
        assert events.PLAIN[kind] not in filtered.text
    assert 'value="payment_cancelled" selected' in filtered.text
    assert "Clear filter" in filtered.text
    assert 'href="/app/security-events"' in filtered.text
    assert "Times are shown in Vilnius time (Europe/Vilnius)." in filtered.text

    wrong_password = await client.get("/app/security-events?type=signin_failed")
    assert events.PLAIN[events.SIGNIN_FAILED] in wrong_password.text
    assert events.PLAIN[events.TOTP_FAILED] not in wrong_password.text

    wrong_code = await client.get("/app/security-events?type=totp_failed")
    assert events.PLAIN[events.TOTP_FAILED] in wrong_code.text
    assert events.PLAIN[events.SIGNIN_FAILED] not in wrong_code.text

    cleared = await client.get("/app/security-events?type=")
    for kind in (
        events.CODE_EXPIRED, events.PAYMENT_CANCELLED, events.PAYMENT_DECLINED,
        events.SIGNIN_FAILED, events.TOTP_FAILED,
    ):
        assert events.PLAIN[kind] in cleared.text, kind
    assert "Clear filter" not in cleared.text

    # Failed attempts stay in Security events; the Audit log stays for
    # successful admin changes only.
    audit = await client.get("/app/audit")
    assert audit.status_code == 200
    for kind in (
        events.PAYMENT_CANCELLED, events.PAYMENT_DECLINED,
        events.SIGNIN_FAILED, events.TOTP_FAILED,
    ):
        assert events.PLAIN[kind] not in audit.text, kind


async def test_all_dashboard_filters_use_the_shared_dropdown(client):
    await make_org()
    await signin(client)
    events_page = await client.get("/app/security-events")
    audit_page = await client.get("/app/audit")
    txn_page = await client.get("/app/transactions")

    for page in (events_page, audit_page, txn_page):
        assert "/static/ui.js?v=4" in page.text
        assert "Times are shown in Vilnius time (Europe/Vilnius)." in page.text
    # Security events and Transactions share the header Location dropdown.
    for page in (events_page, txn_page):
        assert 'id="location-filter" name="location"' in page.text
    # The Audit log has no filter dropdowns, so there is nothing to open.
    assert "<select" not in audit_page.text

    for select_id, name in (
        ("txn-context-type", "context_type"), ("txn-period", "period"),
        ("txn-status", "status"), ("txn-kiosk", "kiosk"),
    ):
        assert f'id="{select_id}" name="{name}"' in txn_page.text
        assert f'for="{select_id}"' in txn_page.text
    assert "Location" in audit_page.text


def test_filter_dropdown_script_and_styles_support_click_keyboard_mobile():
    ui = (ROOT / "app/static/ui.js").read_text(encoding="utf-8")
    css = (ROOT / "app/static/app.css").read_text(encoding="utf-8")
    for token in (
        "enhanceFilterSelect",
        "form.filters select, form.location-switch select",
        '"aria-haspopup", "listbox"', '"aria-expanded"', "aria-activedescendant",
        'key === "ArrowDown"', 'key === "ArrowUp"', 'key === "Home"',
        'key === "End"', 'key === "Enter" || key === " "',
        'key === "Escape"', 'key === "Tab"',
        'dispatchEvent(new Event("change", { bubbles: true }))',
        'closest(".select-wrap")',
    ):
        assert token in ui, token
    for token in (
        ".select-wrap", ".select-toggle", ".select-toggle-value", ".select-caret",
        ".select-menu", ".select-menu[hidden]", ".select-option",
        "max-height: min(320px, 55vh)", ".location-switch .select-menu",
    ):
        assert token in css, token


def test_optional_registration_limits_and_slideshow_wording():
    register = (ROOT / "app/templates/auth/register.html").read_text(encoding="utf-8")
    assert "max 40 characters" in register
    assert "max 60 characters" in register
    assert 'maxlength="40"' in register and 'maxlength="60"' in register
    landing = (ROOT / "app/templates/public/landing.html").read_text(encoding="utf-8")
    assert "Auto-play on" in landing and "Auto-play off" in landing
    hero = (ROOT / "app/static/hero.js").read_text(encoding="utf-8")
    assert "userPaused ? labels.reduced : labels.autoOn" in hero
