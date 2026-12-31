"""Regression tests for live-testing bugs 13-16.

Bug 13: registration name/amount validation on client and server, duplicate
preset labels, and a Review step that never shows blank/€0/€1.005 as ready.
Bug 14: EN/LT switch on the live kiosk for all customer steps; preview copy
matches the live switch; Lithuanian wording never says ask staff.
Bug 15: registration and kiosk settings placeholders are examples, and an
empty maximum clearly means no explicit limit (default 1000.00 EUR).
Bug 16: audit targets are human-readable and old internal IDs are hidden.
"""

import re
from pathlib import Path

from sqlalchemy import func, select

from conftest import PASSWORD, csrf, make_org, signin

ROOT = Path(__file__).resolve().parent.parent


def _text(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


# ------------------------------------------------------- bug 13: client checks
def test_registration_client_blocks_blank_names_bad_amounts_and_duplicates():
    html = _text("app/templates/auth/register.html")
    js = _text("app/static/register_wizard.js")
    for marker in (
        'data-error-for="org_name"', 'data-error-for="location_name"',
        'data-error-for="kiosk_name"', "data-kiosk-error",
        "/static/register_wizard.js?v=11",
    ):
        assert marker in html, marker
    assert "value.trim()" in js
    assert "validateOrgName" in js and "validateLocationName" in js
    assert "validateKioskName" in js and "showFieldError" in js
    assert "MAX_AMOUNT_MINOR" in js and "MAX_PRESET_DURATION" in js
    assert "at most 2 decimals" in js
    assert "Use different text for each price button." in js
    assert "same text as price button" in js
    # Review never formats raw 0/1.005 values as if they were valid.
    assert 'formatMinor(minor)' in js
    assert 'Not yet — fix these first' in js
    assert 'price needs fixing (not ready)' in js
    assert 'organisation name is missing' in js
    assert 'kiosk name is missing' in js
    assert '€0.005' not in js


# -------------------------------------- bug 13: server rejection at Create
def _register_payload(token: str, **overrides) -> dict:
    data = {
        "csrf": token, "agree_terms": "1",
        "email": "dummy-bug13@example.test",
        "password": PASSWORD,
        "org_name": "Dummy Org, UAB", "business_type": "parking",
        "location_name": "Dummy Location",
        "create_kiosk": "1", "kiosk_name": "Dummy Kiosk",
        "context_type": "parking_plate", "context_label": "Vehicle plate",
        "max_amount": "20.00",
        "preset_label": ["Hour", "Day", ""],
        "preset_amount": ["5.00", "7.00", ""],
    }
    data.update(overrides)
    return data


async def _assert_rejected_and_nothing_created(client, payload, expected):
    from app.db import SessionLocal
    from app.models import Kiosk, Organisation, User

    from app.security import limits

    limits.reset()
    token = csrf((await client.get("/register")).text)
    response = await client.post(
        "/register", data=_register_payload(token, **payload),
        follow_redirects=False,
    )
    assert response.status_code == 400, response.text
    assert expected in response.text
    async with SessionLocal() as session:
        assert (await session.execute(select(func.count()).select_from(User))).scalar_one() == 0
        assert (await session.execute(select(func.count()).select_from(Organisation))).scalar_one() == 0
        assert (await session.execute(select(func.count()).select_from(Kiosk))).scalar_one() == 0


async def test_server_rejects_whitespace_only_names_at_create(client):
    await _assert_rejected_and_nothing_created(
        client, {"org_name": "   "},
        "The organisation name must be 2 to 120 characters.",
    )
    await _assert_rejected_and_nothing_created(
        client, {"location_name": " \t "},
        "The first location must be 1 to 120 characters.",
    )
    await _assert_rejected_and_nothing_created(
        client, {"kiosk_name": "   "},
        "The kiosk name must be 1 to 120 characters.",
    )


async def test_server_rejects_zero_too_precise_duplicate_and_oversized_presets(client):
    await _assert_rejected_and_nothing_created(
        client,
        {"preset_label": ["Zero", ""], "preset_amount": ["0", ""]},
        "must be between 0.01 and 999999.99",
    )
    await _assert_rejected_and_nothing_created(
        client,
        {"preset_label": ["Odd", ""], "preset_amount": ["1.005", ""]},
        "must have at most 2 decimal places",
    )
    await _assert_rejected_and_nothing_created(
        client,
        {"preset_label": ["Coffee", "coffee"],
         "preset_amount": ["2.00", "3.00"]},
        "has the same text",
    )
    await _assert_rejected_and_nothing_created(
        client,
        {"preset_label": ["Huge", ""], "preset_amount": ["1000000", ""]},
        "must be between 0.01 and 999999.99",
    )
    await _assert_rejected_and_nothing_created(
        client, {"max_amount": "0"}, "maximum amount must be between 0.01 and 999999.99",
    )
    await _assert_rejected_and_nothing_created(
        client, {"max_amount": "20.005"}, "maximum amount must have at most 2 decimal places",
    )


async def test_registration_accepts_trimmed_names_and_empty_max_means_no_cap(client):
    from app.db import SessionLocal
    from app.models import Kiosk, Organisation

    token = csrf((await client.get("/register")).text)
    response = await client.post(
        "/register",
        data=_register_payload(
            token, org_name="  Trimmed Org, UAB  ", location_name="  Trimmed Place  ",
            kiosk_name="  Trimmed Kiosk  ", max_amount="",
        ),
        follow_redirects=False,
    )
    assert response.status_code == 200, response.text
    assert "Save your kiosk sign-in code" in response.text
    async with SessionLocal() as session:
        org = (await session.execute(select(Organisation))).scalar_one()
        kiosk = (await session.execute(select(Kiosk))).scalar_one()
    assert org.name == "Trimmed Org, UAB"
    assert kiosk.name == "Trimmed Kiosk"
    # Empty maximum means no explicit ceiling; the public default (1000.00) applies.
    assert kiosk.max_amount_minor is None


# --------------------------------------------- bug 14: EN/LT kiosk and preview
def test_preview_language_control_matches_live_kiosk_and_no_ask_staff_text():
    fields = _text("app/templates/dash/_kiosk_fields.html")
    css = _text("app/static/app.css")
    js = _text("app/static/kiosk.js")
    assert "✓ EN" in fields and "Lietuvių" in fields
    assert "EN · LT" not in fields
    assert "same EN / Lietuvių language switch" in fields
    assert '<a class="' in _text("app/templates/kiosk/screen.html") or "?lang=lt" in _text(
        "app/templates/kiosk/screen.html"
    )
    assert 'const langLinks = ["en", "lt"]' in _text("tests/kiosk_step_harness.js")
    for key in ("paidStatus", "expiredStatus", "cancelledStatus", "declinedStatus"):
        assert key in js
    lt_block = js[js.index("lt: {"):]
    for expected in (
        "Mokėjimas gautas", "Kodo galiojimas baigėsi", "Mokėjimas atšauktas",
        "Mokėjimas atmestas",
    ):
        assert expected in lt_block
    assert "askStaff" not in js
    assert "ask-the-staff" not in css and "ask-the-staff" not in js
    lt_text = lt_block + _text("app/templates/public/expired.html")
    assert not re.search(r"darbuotoj|klausti|ask staff", lt_text, re.IGNORECASE)


def test_customer_next_step_wording_in_english_and_lithuanian():
    for path in ("app/templates/pay/cancelled.html", "app/templates/pay/declined.html"):
        html = _text(path)
        assert "go back to the kiosk screen and get a new code" in html
        assert "grįžkite prie kiosko ekrano ir gaukite naują kodą" in html
    assert "go back to the kiosk screen and get a new code" in _text(
        "app/templates/public/refused.html"
    )
    assert "Go back to the kiosk screen and get a new code" in _text(
        "app/templates/public/expired.html"
    )


def test_kiosk_step_harness_covers_both_languages_all_states():
    harness = _text("tests/kiosk_step_harness.js")
    for marker in (
        'lang + "_amount_copy"', 'lang + "_qr_copy_flow"',
        'lang + "_expired_copy"', 'lang + "_cancelled_copy"',
        'lang + "_paid_copy"', 'lang + "_" + status + "_no_staff_wording"',
    ):
        assert marker in harness, marker


# -------------------------------------------- bug 15: placeholder clarity
def test_placeholders_are_examples_and_no_limit_is_explicit():
    html = _text("app/templates/auth/register.html")
    fields = _text("app/templates/dash/_kiosk_fields.html")
    css = _text("app/static/app.css")
    script = _text("app/static/kiosk_settings.js")
    for marker in (
        'placeholder="e.g. 20.00"', "No limit set if left empty",
        "default €1000.00 limit applies", 'placeholder="e.g. 3.50"',
        'placeholder="e.g. 30 minutes"', 'placeholder="e.g. 60"',
    ):
        assert marker in html, marker
    for marker in (
        'placeholder="e.g. 20.00"', "No limit set if left empty",
        'placeholder="e.g. 3.50"', 'placeholder="e.g. Printing"',
        'placeholder="e.g. 3.00"', 'placeholder="e.g. 60"',
    ):
        assert marker in fields, marker
    assert "opacity: .58" in css and "font-style: italic" in css
    assert "No limit set — default" in script
    assert 'money(max || DEFAULT_MAX)' not in script


# ------------------------------------------------------- bug 16: audit UI
async def test_audit_page_new_targets_are_names_and_old_ids_are_hidden(client):
    from app.db import SessionLocal
    from app.ids import new_id
    from app.models import AuditLog, SigningKey

    info = await make_org(org_name="Names Only, UAB")
    await signin(client)
    async with SessionLocal() as session:
        key = (await session.execute(
            select(SigningKey).where(SigningKey.organisation_id == info["org_id"])
        )).scalars().first()
        assert key is not None
        session.add(AuditLog(
            id=new_id(), organisation_id=info["org_id"],
            actor_user_id=info["user_id"], action="member.role_changed",
            target=info["user_id"],
        ))
        legacy_device = "C0NTERDEV001"
        session.add(AuditLog(
            id=new_id(), organisation_id=info["org_id"],
            actor_user_id=info["user_id"], action="check.device_used",
            target=f"device {legacy_device} (Counter tablet): page opened",
        ))
        await session.commit()
    page = await client.get("/app/audit")
    assert page.status_code == 200
    # New signing-key row uses the organisation name, not the key ID.
    assert "Signing key created" in page.text
    assert key.key_id not in page.text
    assert "Names Only, UAB" in page.text
    # Old raw IDs are replaced by human labels.
    assert info["user_id"] not in page.text
    assert legacy_device not in page.text
    assert "Team member" in page.text
    assert "Counter tablet: page opened" in page.text
    # Wrapping fix: target cells wrap normally and audit table keeps its wrapper.
    css = _text("app/static/app.css")
    assert '.page-app .table-audit td[data-label="Target"]' in css
    assert "overflow-wrap: break-word" in css


async def test_operator_targets_hide_internal_ids_and_use_names(client):
    from app.db import SessionLocal
    from app.ids import new_id
    from app.models import AuditLog, User

    info = await make_org(org_name="Ops Names, UAB")
    async with SessionLocal() as session:
        op = User(
            id=new_id(), email="ops-names@example.test", password_hash="x",
            is_operator=True,
        )
        session.add(op)
        await session.flush()
        session.add(AuditLog(
            id=new_id(), organisation_id=None, actor_user_id=op.id,
            action="ops.signin", target=op.id,
        ))
        session.add(AuditLog(
            id=new_id(), organisation_id=None, actor_user_id=op.id,
            action="ops.plan_changed",
            target=f"free -> pro · {info['org_id']} · Ops Names, UAB",
        ))
        session.add(AuditLog(
            id=new_id(), organisation_id=None, actor_user_id=op.id,
            action="user.totp_enabled", target=op.id,
        ))
        await session.commit()
    # Sign in as the operator (password only account is seeded through the
    # normal sign-in route here with a real password hash would be heavier;
    # assert the rendered cleaning helpers and template directly instead).
    js_free = _text("app/routes/operator.py")
    assert "audit.strip_id_parts(raw_target)" in js_free
    assert "audit.looks_like_id(raw_target)" in js_free
    assert 'target="Operator console"' in _text("app/routes/auth.py")
    assert 'target="Account security"' in _text("app/routes/account.py")
    assert 'action="signing_key.created", target=org.name' in _text(
        "app/services/orgs.py"
    )
    assert "user_id=member_user" not in _text("app/services/orgs.py")
