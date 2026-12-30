"""FR-32, FR-33: kiosk context — which car, order or table a payment is for.

Staff configure the context per kiosk, the customer enters the value before a
code is issued, and the snapshot is stored on the payment request only. The
signed payload stays nine fields and never carries the value.
"""

import base64
import re

import pytest
from sqlalchemy import func, select

from conftest import csrf, first_location, kiosk_headers, make_org, signin

PASSWORD = "Correct-Horse-Battery-9!"
MISSING = object()


# ------------------------------------------------------------------ helpers
async def enrol(client, location_id, name="Kiosk 2", **fields):
    token = csrf((await client.get("/app/locations")).text)
    data = {"name": name, "csrf": token}
    data.update(fields)
    response = await client.post(f"/app/locations/{location_id}/kiosks/new", data=data)
    assert response.status_code == 200, response.text
    kiosk_id = re.search(r"<code>([A-Z0-9]{12})</code>", response.text).group(1)
    secret = re.search(r"<code>(ksk_[^<]+)</code>", response.text).group(1)
    return kiosk_id, secret


async def save_context(client, kiosk_id, context_type, context_label=""):
    token = csrf((await client.get(f"/app/kiosks/{kiosk_id}")).text)
    return await client.post(
        f"/app/kiosks/{kiosk_id}/settings",
        data={
            "csrf": token, "amount_mode": "customer",
            "context_type": context_type, "context_label": context_label,
        },
    )


async def setup_kiosk(client, context_type=None, context_label=""):
    info = await make_org()
    await signin(client)
    location_id = await first_location(client)
    kiosk_id, secret = await enrol(client, location_id)
    if context_type:
        response = await save_context(client, kiosk_id, context_type, context_label)
        assert response.status_code == 303, response.text
    return info, location_id, kiosk_id, secret


async def issue_raw(client, kiosk_id, secret, amount_minor=500,
                    description="Parking, 1 hour", context_value=MISSING):
    body = {"amount_minor": amount_minor, "currency": "EUR", "description": description}
    if context_value is not MISSING:
        body["context_value"] = context_value
    return await client.post(
        "/kiosk/api/codes", json=body, headers=kiosk_headers(kiosk_id, secret)
    )


async def request_count(db):
    from app.models import PaymentRequest

    return (
        await db.execute(select(func.count()).select_from(PaymentRequest))
    ).scalar_one()


async def stored_request(db, request_id):
    from app.models import PaymentRequest

    db.expire_all()
    return await db.get(PaymentRequest, request_id)


async def pay_through(client, address):
    scan = await client.get(address, follow_redirects=False)
    assert scan.status_code == 303, scan.text
    form = await client.get("/pay/session")
    assert form.status_code == 200, form.text
    paid = await client.post("/pay/session/pay", follow_redirects=True)
    assert paid.status_code == 200, paid.text
    return form, paid


async def add_member(db, org_id, email, role, location_ids):
    from app.ids import new_id
    from app.models import Membership, MembershipLocation, User
    from app.security import passwords

    user = User(id=new_id(), email=email, password_hash=passwords.hash_password(PASSWORD))
    db.add(user)
    await db.flush()
    membership = Membership(id=new_id(), organisation_id=org_id, user_id=user.id, role=role)
    db.add(membership)
    await db.flush()
    for location_id in location_ids:
        db.add(MembershipLocation(membership_id=membership.id, location_id=location_id))
    await db.commit()
    return user


# ------------------------------------------------------------------ validation
def test_fr_32_plate_is_normalised_compact_and_grouped_for_display():
    from app.services import kiosk_context as ctx

    for entered in ("ABC123", "abc 123", " ABC-123 ", "aBc123"):
        snapshot = ctx.validate_value("parking_plate", "Vehicle plate", entered)
        assert snapshot.context_value == "ABC123"
        assert snapshot.display_value == "ABC 123"
        assert snapshot.display == "Vehicle plate: ABC 123"
    # A foreign plate keeps its compact form and is shown as stored.
    foreign = ctx.validate_value("parking_plate", None, "ab-12-cd")
    assert foreign.context_value == "AB12CD"
    assert foreign.display_value == "AB12CD"
    assert foreign.context_label == "Vehicle plate"


def test_fr_32_plate_rejects_unsafe_or_wrong_length_values():
    from app.services import kiosk_context as ctx

    for entered in ("", "  ", None, "A", "ABCDEFGHIJKLM", "ABC 12!", "=ABC123",
                    "ABC--123", "-ABC123", "ABC.123", "ĄBC123"):
        with pytest.raises(ctx.ContextError):
            ctx.validate_value("parking_plate", "Vehicle plate", entered)


def test_fr_32_order_table_and_custom_rules_keep_leading_zeros():
    from app.services import kiosk_context as ctx

    order = ctx.validate_value("order_number", None, "0042")
    assert (order.context_value, order.display_value) == ("0042", "0042")
    table = ctx.validate_value("table", None, "007")
    assert table.context_value == "007"
    custom = ctx.validate_value("custom", "Locker number", "A-12")
    assert (custom.context_label, custom.context_value) == ("Locker number", "A-12")

    for kind, entered in (
        ("order_number", "1234567"), ("order_number", "42A"), ("order_number", ""),
        ("table", "1234"), ("table", "7A"),
        ("custom", "x" * 21), ("custom", "=SUM(A1)"), ("custom", "a b"),
        ("custom", "-abc"), ("custom", None),
    ):
        with pytest.raises(ctx.ContextError):
            ctx.validate_value(kind, "Locker number", entered)


def test_fr_32_context_settings_rules():
    from app.services import kiosk_context as ctx

    assert ctx.parse_context_settings("none", "ignored").context_label is None
    assert ctx.parse_context_settings(None, None).context_type == "none"
    assert ctx.parse_context_settings("parking_plate", "").context_label == "Vehicle plate"
    assert ctx.parse_context_settings("order_number", "Ticket").context_label == "Ticket"
    with pytest.raises(ctx.ContextError):
        ctx.parse_context_settings("custom", "")
    with pytest.raises(ctx.ContextError):
        ctx.parse_context_settings("custom", "x" * 41)
    with pytest.raises(ctx.ContextError):
        ctx.parse_context_settings("colour", "Colour")


def test_fr_32_search_candidates_normalise_plate_and_order():
    from app.services import kiosk_context as ctx

    assert "ABC123" in ctx.search_candidates("abc 123")
    assert "ABC123" in ctx.search_candidates("ABC-123")
    assert "0042" in ctx.search_candidates("42")
    assert "42" in ctx.search_candidates("0042")
    assert ctx.search_candidates("  ") == []


# ------------------------------------------------------------------ issuing
async def test_fr_32_required_context_missing_or_invalid_is_400_and_writes_no_row(client, db):
    _info, _loc, kiosk_id, secret = await setup_kiosk(client, "parking_plate")

    missing = await issue_raw(client, kiosk_id, secret)
    assert missing.status_code == 400, missing.text
    assert missing.json()["field"] == "context_value"
    assert "plate" in missing.json()["error"]

    invalid = await issue_raw(client, kiosk_id, secret, context_value="ABC!")
    assert invalid.status_code == 400, invalid.text
    assert invalid.json()["field"] == "context_value"

    too_long = await issue_raw(client, kiosk_id, secret, context_value="A" * 100)
    assert too_long.status_code == 400, too_long.text

    assert await request_count(db) == 0


async def test_fr_32_none_kiosk_discards_a_supplied_value(client, db):
    _info, _loc, kiosk_id, secret = await setup_kiosk(client)

    me = await client.get("/kiosk/api/me", headers=kiosk_headers(kiosk_id, secret))
    assert me.json()["context_type"] == "none"
    assert me.json()["context_required"] is False

    issued = await issue_raw(client, kiosk_id, secret, context_value="ABC123")
    assert issued.status_code == 200, issued.text
    assert issued.json()["context_value"] is None
    assert issued.json()["context_display"] is None

    row = await stored_request(db, issued.json()["request_id"])
    assert row.context_type is None
    assert row.context_label is None
    assert row.context_value is None


async def test_fr_32_plate_snapshot_is_stored_and_shown_on_the_kiosk(client, db):
    _info, _loc, kiosk_id, secret = await setup_kiosk(client, "parking_plate")

    me = await client.get("/kiosk/api/me", headers=kiosk_headers(kiosk_id, secret))
    assert me.json()["context_type"] == "parking_plate"
    assert me.json()["context_label"] == "Vehicle plate"
    assert me.json()["context_required"] is True
    assert me.json()["context_input_mode"] == "text"

    issued = await issue_raw(client, kiosk_id, secret, context_value="abc 123")
    assert issued.status_code == 200, issued.text
    body = issued.json()
    assert body["context_type"] == "parking_plate"
    assert body["context_value"] == "ABC123"
    assert body["context_display_value"] == "ABC 123"
    assert body["context_display"] == "Vehicle plate: ABC 123"

    row = await stored_request(db, body["request_id"])
    assert (row.context_type, row.context_label, row.context_value) == (
        "parking_plate", "Vehicle plate", "ABC123",
    )

    status = await client.get(
        f"/kiosk/api/codes/{body['request_id']}/status",
        headers=kiosk_headers(kiosk_id, secret),
    )
    assert status.json()["context_display"] == "Vehicle plate: ABC 123"


async def test_fr_32_order_and_table_snapshots(client, db):
    _info, _loc, kiosk_id, secret = await setup_kiosk(client, "order_number")

    me = await client.get("/kiosk/api/me", headers=kiosk_headers(kiosk_id, secret))
    assert me.json()["context_input_mode"] == "numeric"

    issued = await issue_raw(client, kiosk_id, secret, description="Coffee",
                             context_value="0042")
    assert issued.status_code == 200, issued.text
    row = await stored_request(db, issued.json()["request_id"])
    assert (row.context_type, row.context_value) == ("order_number", "0042")

    assert (await save_context(client, kiosk_id, "table")).status_code == 303
    issued = await issue_raw(client, kiosk_id, secret, description="Dinner",
                             context_value="007")
    assert issued.status_code == 200, issued.text
    row = await stored_request(db, issued.json()["request_id"])
    assert (row.context_type, row.context_label, row.context_value) == (
        "table", "Table number", "007",
    )


async def test_fr_32_custom_context_needs_a_label_then_works(client, db):
    _info, _loc, kiosk_id, secret = await setup_kiosk(client)

    refused = await save_context(client, kiosk_id, "custom", "")
    assert refused.status_code == 400
    assert "A custom label is needed" in refused.text

    assert (await save_context(client, kiosk_id, "custom", "Locker number")).status_code == 303
    issued = await issue_raw(client, kiosk_id, secret, description="Locker",
                             context_value="A-12")
    assert issued.status_code == 200, issued.text
    row = await stored_request(db, issued.json()["request_id"])
    assert (row.context_type, row.context_label, row.context_value) == (
        "custom", "Locker number", "A-12",
    )

    form, _receipt = await pay_through(client, issued.json()["address"])
    assert "Locker number" in form.text
    assert "A-12" in form.text
    assert "Is this yours?" in form.text


async def test_fr_32_fixed_mode_still_needs_context_before_issue(client):
    await make_org()
    await signin(client)
    kiosk_id, secret = await enrol(
        client, await first_location(client),
        amount_mode="fixed", fixed_amount="5.00", fixed_label="Parking, 1 hour",
        context_type="parking_plate", context_label="",
    )

    wrong_amount = await issue_raw(client, kiosk_id, secret, amount_minor=600,
                                   context_value="ABC123")
    assert wrong_amount.status_code == 409

    no_plate = await issue_raw(client, kiosk_id, secret, amount_minor=500)
    assert no_plate.status_code == 400

    issued = await issue_raw(client, kiosk_id, secret, amount_minor=500,
                             context_value="ABC123")
    assert issued.status_code == 200, issued.text
    assert issued.json()["description"] == "Parking, 1 hour"
    assert issued.json()["context_display"] == "Vehicle plate: ABC 123"


async def test_fr_33_payload_stays_nine_fields_without_the_plate(client):
    _info, _loc, kiosk_id, secret = await setup_kiosk(client, "parking_plate")
    issued = await issue_raw(client, kiosk_id, secret, context_value="ABC123")
    assert issued.status_code == 200, issued.text

    payload_b64 = issued.json()["address"].split("/pay/", 1)[1].rsplit(".", 1)[0]
    payload = base64.urlsafe_b64decode(payload_b64 + "=" * (-len(payload_b64) % 4))
    assert len(payload.decode().split("|")) == 9
    assert b"ABC123" not in payload


# ------------------------------------------------------------------ customer pages
async def test_fr_33_pay_page_and_receipt_show_the_snapshot(client):
    _info, _loc, kiosk_id, secret = await setup_kiosk(client, "parking_plate")
    issued = await issue_raw(client, kiosk_id, secret, context_value="abc-123")
    assert issued.status_code == 200, issued.text

    form, receipt = await pay_through(client, issued.json()["address"])
    assert "Vehicle plate" in form.text
    assert "ABC 123" in form.text
    assert "Is this your car?" in form.text
    assert "Vehicle plate" in receipt.text
    assert "ABC 123" in receipt.text


async def test_fr_33_config_change_does_not_rewrite_history(client, db):
    _info, _loc, kiosk_id, secret = await setup_kiosk(client, "parking_plate")
    issued = await issue_raw(client, kiosk_id, secret, context_value="ABC123")
    assert issued.status_code == 200, issued.text
    request_id = issued.json()["request_id"]

    # Staff switch the kiosk to order numbers after the code was issued.
    assert (await save_context(client, kiosk_id, "order_number")).status_code == 303

    row = await stored_request(db, request_id)
    assert (row.context_type, row.context_label, row.context_value) == (
        "parking_plate", "Vehicle plate", "ABC123",
    )

    form, _receipt = await pay_through(client, issued.json()["address"])
    assert "Vehicle plate" in form.text and "ABC 123" in form.text
    assert "Is this your car?" in form.text

    # The next code follows the new configuration.
    refused = await issue_raw(client, kiosk_id, secret, context_value="ABC123")
    assert refused.status_code == 400
    accepted = await issue_raw(client, kiosk_id, secret, context_value="0042")
    assert accepted.status_code == 200, accepted.text


# ------------------------------------------------------------------ dashboard

async def search_post(client, query):
    page = await client.get("/app/transactions")
    return await client.post("/app/transactions", data={
        "q": query, "status": "", "location": "", "csrf": csrf(page.text)})

async def test_fr_33_search_is_normalised_and_organisation_scoped(client):
    _info, _loc, kiosk_id, secret = await setup_kiosk(client, "parking_plate")
    issued = await issue_raw(client, kiosk_id, secret, context_value="ABC123")
    await pay_through(client, issued.json()["address"])

    for query in ("abc 123", "ABC-123", "abc123"):
        page = await search_post(client, query)
        assert page.status_code == 200
        assert "Vehicle plate: ABC 123" in page.text, query

    detail = await client.get(f"/app/transactions/{issued.json()['request_id']}")
    assert "Vehicle plate" in detail.text and "ABC 123" in detail.text

    # Another organisation searching the same plate sees nothing.
    await make_org(email="other@example.test", org_name="Other, UAB",
                   location_name="Other parking")
    await signin(client, email="other@example.test")
    page = await search_post(client, "ABC123")
    assert page.status_code == 200
    assert "ABC 123" not in page.text
    assert "No transactions in this view" in page.text


async def test_fr_33_csv_export_has_context_and_is_owner_only(client, db):
    info, location_id, kiosk_id, secret = await setup_kiosk(client, "parking_plate")
    issued = await issue_raw(client, kiosk_id, secret, context_value="ABC123")
    await pay_through(client, issued.json()["address"])

    page = await client.get("/app/transactions")
    export = await client.post(
        "/app/transactions/export", data={"csrf": csrf(page.text)}
    )
    assert export.status_code == 200, export.text
    assert "context_type,context_label,context_value,context_display" in export.text
    assert "parking_plate,Vehicle plate,ABC123,Vehicle plate: ABC 123" in export.text

    await add_member(db, info["org_id"], "viewer@example.test", "viewer", [location_id])
    await signin(client, email="viewer@example.test")
    page = await client.get("/app/transactions")
    refused = await client.post(
        "/app/transactions/export", data={"csrf": csrf(page.text)}
    )
    assert refused.status_code == 403


async def test_fr_32_viewer_cannot_change_context_settings(client, db):
    info, location_id, kiosk_id, _secret = await setup_kiosk(client)
    await add_member(db, info["org_id"], "viewer@example.test", "viewer", [location_id])
    await signin(client, email="viewer@example.test")

    page = await client.get("/app/kiosks")
    token = csrf(page.text)
    response = await client.post(
        f"/app/kiosks/{kiosk_id}/settings",
        data={"csrf": token, "amount_mode": "customer",
              "context_type": "parking_plate", "context_label": ""},
    )
    assert response.status_code == 403


# ------------------------------------------------------------------ flag and pages
async def test_fr_32_emergency_flag_pauses_asking_but_keeps_settings(client, db, monkeypatch):
    from app.models import Kiosk
    from app.settings import get_settings

    _info, _loc, kiosk_id, secret = await setup_kiosk(client, "parking_plate")
    monkeypatch.setattr(get_settings(), "feature_kiosk_context", False)

    me = await client.get("/kiosk/api/me", headers=kiosk_headers(kiosk_id, secret))
    assert me.json()["context_type"] == "none"
    assert me.json()["context_required"] is False

    # A value supplied while the flag is off is discarded, never stored.
    issued = await issue_raw(client, kiosk_id, secret, context_value="ABC123")
    assert issued.status_code == 200, issued.text
    assert issued.json()["context_value"] is None
    assert issued.json()["context_display"] is None
    row = await stored_request(db, issued.json()["request_id"])
    assert row.context_type is None
    assert row.context_label is None
    assert row.context_value is None

    # Staff can still configure context while the flag is off.
    assert (await save_context(client, kiosk_id, "order_number")).status_code == 303
    db.expire_all()
    kiosk = await db.get(Kiosk, kiosk_id)
    assert kiosk.context_type == "order_number"
    assert kiosk.context_label == "Order number"


async def test_fr_33_privacy_and_kiosk_screen_mention_context(client):
    privacy = await client.get("/privacy")
    assert privacy.status_code == 200
    assert "vehicle plate can identify" in privacy.text
    assert "no public search by plate" in privacy.text
    assert "Retention:" in privacy.text

    screen = await client.get("/kiosk/screen")
    assert screen.status_code == 200
    assert 'id="context-value"' in screen.text
    assert 'id="code-context"' in screen.text


async def test_fr_33_search_partial_wildcard_and_description_do_not_match(client):
    _info, _loc, kiosk_id, secret = await setup_kiosk(client, "parking_plate")
    issued = await issue_raw(client, kiosk_id, secret, context_value="ABC123")
    await pay_through(client, issued.json()["address"])

    # Exact after normalisation only: no partial-plate browse, no LIKE
    # wildcards, and no substring search over the description.
    for query in ("ABC", "ABC12", "BC123", "%", "ABC_123", "ABC%123",
                  "Parking", "hour"):
        page = await search_post(client, query)
        assert page.status_code == 200, query
        assert "Vehicle plate: ABC 123" not in page.text, query
        assert "No transactions in this view" in page.text, query

    # The reference still matches exactly.
    page = await search_post(client, issued.json()["ref"])
    assert "Vehicle plate: ABC 123" in page.text


async def test_fr_33_csv_export_neutralises_a_formula_label(client):
    from app.routes.dash import _csv_safe

    # Leading spaces do not hide a formula from a spreadsheet.
    assert _csv_safe("  =SUM(A1)") == "'  =SUM(A1)"
    assert _csv_safe("\t@SUM(A1)") == "'\t@SUM(A1)"
    assert _csv_safe("Vehicle plate") == "Vehicle plate"

    _info, _loc, kiosk_id, secret = await setup_kiosk(
        client, "custom", "=SUM(A1)"
    )
    issued = await issue_raw(client, kiosk_id, secret, description="Locker",
                             context_value="A-12")
    assert issued.status_code == 200, issued.text
    await pay_through(client, issued.json()["address"])

    page = await client.get("/app/transactions")
    export = await client.post(
        "/app/transactions/export", data={"csrf": csrf(page.text)}
    )
    assert export.status_code == 200, export.text
    assert "custom,'=SUM(A1),A-12,'=SUM(A1): A-12" in export.text
    assert ",=SUM(A1)" not in export.text


async def test_fr_33_context_label_is_escaped_not_executed(client):
    label = "<script>alert(1)</script>"
    _info, _loc, kiosk_id, secret = await setup_kiosk(client, "custom", label)
    issued = await issue_raw(client, kiosk_id, secret, description="Locker",
                             context_value="A-12")
    assert issued.status_code == 200, issued.text
    form, receipt = await pay_through(client, issued.json()["address"])

    for page in (form, receipt):
        assert label not in page.text
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page.text

    transactions = await search_post(client, "A-12")
    assert label not in transactions.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in transactions.text

    detail = await client.get(f"/app/kiosks/{kiosk_id}")
    assert label not in detail.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in detail.text


async def test_fr_32_non_string_context_value_is_400_not_422(client, db):
    _info, _loc, kiosk_id, secret = await setup_kiosk(client, "parking_plate")
    for supplied in (123, ["ABC123"], {"plate": "ABC123"}, True):
        refused = await issue_raw(client, kiosk_id, secret, context_value=supplied)
        assert refused.status_code == 400, refused.text
        assert refused.json()["field"] == "context_value"
    assert await request_count(db) == 0


async def test_fr_32_revoked_kiosk_settings_are_rejected_and_audited(client, db):
    from app.models import AuditLog, Kiosk

    _info, _loc, kiosk_id, _secret = await setup_kiosk(client, "parking_plate")
    assert (await save_context(client, kiosk_id, "order_number")).status_code == 303

    targets = list(
        (await db.execute(select(AuditLog.target))).scalars()
    )
    assert any(
        "context parking_plate (Vehicle plate) -> order_number (Order number)"
        in (target or "")
        for target in targets
    ), targets

    token = csrf((await client.get(f"/app/kiosks/{kiosk_id}")).text)
    revoked = await client.post(
        f"/app/kiosks/{kiosk_id}/revoke", data={"csrf": token},
        follow_redirects=False,
    )
    assert revoked.status_code == 303, revoked.text

    token = csrf((await client.get("/app/locations")).text)
    refused = await client.post(
        f"/app/kiosks/{kiosk_id}/settings",
        data={"csrf": token, "amount_mode": "customer",
              "context_type": "parking_plate", "context_label": ""},
    )
    assert refused.status_code == 400, refused.text
    assert "disconnected kiosk cannot be changed" in refused.text
    db.expire_all()
    kiosk = await db.get(Kiosk, kiosk_id)
    assert kiosk.context_type == "order_number"


async def test_fr_32_print_job_context_wording_and_validation(client):
    """A print shop custom label drives the kiosk placeholder, help and errors."""
    _info, _location, kiosk_id, secret = await setup_kiosk(
        client, "custom", "Print job code"
    )
    me = await client.get(
        "/kiosk/api/me", headers=kiosk_headers(kiosk_id, secret)
    )
    assert me.status_code == 200, me.text
    body = me.json()
    assert body["context_type"] == "custom"
    assert body["context_label"] == "Print job code"
    assert body["context_placeholder"] == "e.g. P-042"
    assert "print job" in body["context_prompt"]
    assert "P-042" in body["context_help"]
    assert body["context_input_mode"] == "text"
    issued = await issue_raw(
        client, kiosk_id, secret, description="Printing", context_value="P-042"
    )
    assert issued.status_code == 200, issued.text
    assert issued.json()["context_display"] == "Print job code: P-042"
    # Spaces are not part of the format; the error names the print job
    # code and gives the same short example as the screen.
    refused = await issue_raw(
        client, kiosk_id, secret, description="Printing", context_value="P 042"
    )
    assert refused.status_code == 400
    assert "print job code is up to 20 letters" in refused.json()["error"]
    assert "P-042" in refused.json()["error"]
